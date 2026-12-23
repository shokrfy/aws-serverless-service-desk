import { Auth, DevAuth } from './auth.js';

const STATUS = {
  pending_approval: 'Waiting for approval', open: 'Open', in_progress: 'In progress', waiting: 'On hold',
  resolved: 'Resolved', closed: 'Closed', rejected: 'Rejected',
};
// The same table as TRANSITIONS in domain.py. The API checks it again; here it only decides which buttons to show.
const NEXT = {
  open: { in_progress: 'Start work', waiting: 'Put on hold', resolved: 'Resolve' },
  in_progress: { waiting: 'Put on hold', resolved: 'Resolve', open: 'Back to queue' },
  waiting: { in_progress: 'Resume', resolved: 'Resolve' },
  resolved: { closed: 'Close', in_progress: 'Reopen' },
};
const EVENT = {
  created: 'opened the ticket', commented: 'commented', approved: 'approved the request', rejected: 'rejected the request',
  expired: 'Nobody decided in time, so the request expired', resolved: 'resolved the ticket', updated: 'changed the ticket',
  sla_breached: 'SLA time ran out',
};
const PRIORITY = { P1: 'P1, work is stopped', P2: 'P2, work is badly affected', P3: 'P3, normal', P4: 'P4, when you have time' };
const ACTIVE = ['pending_approval', 'open', 'in_progress', 'waiting'];

const $ = (selector) => document.querySelector(selector);
let auth, me, timer;

// Builds elements without innerHTML, so text typed by a user can never become markup.
function h(tag, props = {}, ...children) {
  const [name, ...classes] = tag.split('.');
  const node = document.createElement(name);
  if (classes.length) node.className = classes.join(' ');
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'width') node.style.width = value;
    else if (key in node && key !== 'list') node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.flat(9).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

function toast(text) {
  $('#toast').textContent = text;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { $('#toast').textContent = ''; }, 5000);
}

async function api(method, path, body) {
  const answer = await fetch(`/api${path}`, {
    method,
    headers: { authorization: `Bearer ${auth.token}`, ...(body && { 'content-type': 'application/json' }) },
    body: body && JSON.stringify(body),
  });
  if (answer.status === 401) { auth.signIn(); return new Promise(() => {}); }
  const data = await answer.json().catch(() => ({}));
  if (!answer.ok) throw new Error(data.error ?? (answer.status === 429 ? 'Too many requests, wait a moment' : `Request failed (${answer.status})`));
  return data;
}

// Runs an action once: the button is off while it works, and an error becomes a message instead of a broken page.
const act = (work) => async (event) => {
  event.preventDefault();
  const button = event.submitter ?? event.currentTarget;
  button.disabled = true;
  try { await work(event); } catch (error) { toast(error.message); } finally { button.disabled = false; }
};

const isStaff = () => me.groups.length > 0;
const pause = (ms) => new Promise((done) => { setTimeout(done, ms); });

function span(ms) {
  const minutes = Math.floor(Math.abs(ms) / 60000);
  if (minutes < 1) return `${Math.floor(Math.abs(ms) / 1000)}s`;
  if (minutes < 60) return `${minutes}m`;
  if (minutes < 2880) return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
  return `${Math.floor(minutes / 1440)} days`;
}
const ago = (iso) => { const ms = Date.now() - new Date(iso); return ms < 60000 ? 'just now' : `${span(ms)} ago`; };

function slaMeter(ticket) {
  if (!ACTIVE.includes(ticket.status)) return h('span.sla', {}, STATUS[ticket.status]);
  if (!ticket.dueAt) return h('span.sla.quiet', {}, 'Clock starts after approval');
  const left = new Date(ticket.dueAt) - Date.now();
  const share = Math.max(0, Math.min(1, left / (new Date(ticket.dueAt) - new Date(ticket.createdAt))));
  const late = left <= 0 || ticket.breached;
  return h(`div.sla${late ? '.late' : share < 0.25 ? '.soon' : ''}`, {},
    late ? `Overdue by ${span(left)}` : `${span(left)} left`,
    h('div', {}, h('i', { width: late ? '100%' : `${share * 100}%` })));
}

const row = (ticket) => h('li', {}, h('a', { href: `#/t/${ticket.id}` },
  h(`span.pri.${ticket.priority}`, {}, ticket.priority),
  h('span', {}, h('strong', {}, ticket.title),
    h('small', {}, h('span.id', {}, ticket.id), ` · ${ticket.requester} · ${ago(ticket.createdAt)}`)),
  h('small', {}, isStaff() ? (ticket.assignee || 'Nobody yet') : STATUS[ticket.status]),
  slaMeter(ticket)));

function listView(load, emptyText) {
  const rows = h('ul.rows'), more = h('button', { hidden: true }, 'Show more');
  let cursor;
  const next = async () => {
    const page = await load(cursor);
    rows.append(...page.items.map(row));
    cursor = page.cursor;
    more.hidden = !cursor;
    if (!rows.children.length) rows.replaceWith(h('p.empty', {}, emptyText));
  };
  more.onclick = act(next);
  return next().then(() => [rows, more]);
}

function numbers(s) {
  const active = ACTIVE.reduce((sum, status) => sum + s.byStatus[status], 0);
  const number = (value, label, bad) => h(`div.number${bad ? '.bad' : ''}`, {}, h('b', {}, String(value)), h('span', {}, label));
  return h('section.numbers', { 'aria-label': 'Right now' },
    number(active, 'active'), number(s.breached, 'over SLA', s.breached > 0), number(s.unassigned, 'unassigned'),
    h('div.mix', {},
      h('div.stack', {}, Object.entries(s.byPriority).filter(([, n]) => n).map(([p, n]) => h(`i.fill.${p}`, { width: `${n / active * 100}%` }))),
      h('div.legend', {}, Object.entries(s.byPriority).map(([p, n]) => h('span', {}, h(`i.dot.fill.${p}`), `${p}: ${n}`)))));
}

async function queue(status = 'open') {
  const [s, list] = await Promise.all([
    api('GET', '/stats'),
    listView((cursor) => api('GET', `/tickets?${new URLSearchParams({ status, ...(cursor && { cursor }) })}`), 'Nothing here. Good.'),
  ]);
  return [
    h('div.head', {}, h('h1', {}, 'Work queue'), h('a.button', { href: '#/new' }, 'New ticket')), numbers(s),
    h('div.tabs', {}, Object.entries(STATUS).map(([key, label]) => h('a', { href: `#/queue/${key}`, 'aria-current': key === status ? 'page' : undefined },
      label, s.byStatus[key] !== undefined && h('small', {}, String(s.byStatus[key]))))),
    list,
  ];
}

const mine = async () => [
  h('div.head', {}, h('h1', {}, 'My tickets'), h('a.button.primary', { href: '#/new' }, 'New ticket')),
  await listView((cursor) => api('GET', `/tickets${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`), 'No tickets yet. If something is broken, open one.'),
];

function newTicket() {
  const select = (name, options, value) => h('select', { name }, Object.entries(options).map(([key, label]) => h('option', { value: key, selected: key === value }, label)));
  const submit = act(async (event) => {
    const ticket = await api('POST', '/tickets', Object.fromEntries(new FormData(event.target)));
    location.hash = `#/t/${ticket.id}`;
  });
  return [h('div.head', {}, h('h1', {}, 'New ticket')), h('form.form', { onsubmit: submit },
    h('label', {}, 'What do you need?', select('kind', { incident: 'Something is broken', access: 'I need access to something (a manager approves it)' })),
    h('label', {}, 'Title', h('input', { name: 'title', required: true, maxLength: 120, autocomplete: 'off' })),
    h('label', {}, 'Details', h('textarea', { name: 'description', required: true, maxLength: 4000 })),
    h('div.pair', {},
      h('label', {}, 'Category', select('category', { hardware: 'Hardware', software: 'Software', network: 'Network', account: 'Account', other: 'Other' }, 'other')),
      h('label', {}, 'Priority', select('priority', PRIORITY, 'P3'))),
    h('div', {}, h('button.primary', {}, 'Open ticket')))];
}

function eventLine(item) {
  const { text, ...changes } = item.data;
  const words = Object.entries(changes).map(([key, value]) => (key === 'status' ? `status is now “${STATUS[value]}”`
    : key === 'assignee' ? (value ? `assigned to ${value}` : 'assignee removed') : `${key} is now ${value}`));
  return h(`li.${item.type}`, {},
    item.actor !== 'system' && h('strong', {}, `${item.actor} `), item.type === 'updated' ? words.join(', ') : EVENT[item.type],
    h('time', { dateTime: item.at, title: new Date(item.at).toLocaleString() }, ago(item.at)), text && h('p', {}, text));
}

async function upload(ticket, file) {
  if (file.size > 5 * 1024 * 1024) throw new Error('The file is larger than 5 MB');
  const { fileId, upload: target } = await api('POST', `/tickets/${ticket.id}/files`, { name: file.name, contentType: file.type });
  const form = new FormData();
  for (const [key, value] of Object.entries(target.fields)) form.append(key, value);
  form.append('file', file);
  const answer = await fetch(target.url, { method: 'POST', body: form });
  if (!answer.ok) throw new Error('S3 refused the file');
  // The ticket lists the file only after S3 has reported it, which takes a second or two.
  for (let tries = 0; tries < 10; tries += 1) {
    await pause(700);
    if ((await api('GET', `/tickets/${ticket.id}`)).files.some((f) => f.fileId === fileId)) return;
  }
}

async function ticketView(id) {
  const t = await api('GET', `/tickets/${encodeURIComponent(id)}`);
  const change = (fields) => act(async () => { await api('PATCH', `/tickets/${id}`, { ...fields, version: t.version }); await render(); });
  const decide = (decision) => act(async () => {
    await api('POST', `/tickets/${id}/decision`, { decision });
    // The workflow applies the decision a moment later.
    for (let tries = 0; tries < 10; tries += 1) { await pause(500); if ((await api('GET', `/tickets/${id}`)).status !== t.status) break; }
    await render();
  });
  const picker = h('input', { type: 'file', hidden: true, accept: 'image/png,image/jpeg,application/pdf,text/plain' });
  const attach = h('button', { type: 'button', onclick: () => picker.click() }, 'Attach a file');
  picker.onchange = async () => {
    attach.disabled = true;
    try { await upload(t, picker.files[0]); await render(); } catch (error) { toast(error.message); attach.disabled = false; }
  };
  const canDecide = t.status === 'pending_approval' && me.groups.includes('manager') && t.requester !== me.name;
  return [
    h('p.quiet', {}, h('span.id', {}, t.id), ` · ${t.kind === 'access' ? 'Access request' : 'Incident'} · ${t.category}`),
    h('h1', {}, t.title),
    canDecide && h('div.notice', {}, `${t.requester} is asking for access. Approve it?`,
      h('div.actions', {}, h('button.primary', { onclick: decide('approved') }, 'Approve'), h('button.danger', { onclick: decide('rejected') }, 'Reject'))),
    h('div.ticket', {},
      h('div', {}, h('p.body', {}, t.description), h('h2', {}, 'History'), h('ul.log', {}, t.history.map(eventLine)),
        h('form', { onsubmit: act(async (event) => { await api('POST', `/tickets/${id}/comments`, { text: event.target.text.value }); await render(); }) },
          h('label', {}, 'Add a comment', h('textarea', { name: 'text', required: true, maxLength: 2000 })),
          h('p.actions', {}, h('button.primary', {}, 'Comment'), attach, picker))),
      h('aside.side', {}, slaMeter(t),
        h('dl', {}, ...Object.entries({ Status: STATUS[t.status], Priority: t.priority, Requester: t.requester, Assignee: t.assignee || 'Nobody yet', Opened: ago(t.createdAt) })
          .flatMap(([key, value]) => [h('dt', {}, key), h('dd', {}, value)])),
        t.files.length > 0 && h('div', {}, h('h2', {}, 'Files'), t.files.map((f) => h('button', { onclick: act(async () => { location.assign((await api('GET', `/tickets/${id}/files/${f.fileId}`)).url); }) }, `${f.name} (${Math.ceil(f.size / 1024)} KB)`))),
        isStaff() && t.status in NEXT && h('div.actions', {},
          t.assignee !== me.name && t.status !== 'resolved' && h('button.primary', { onclick: change({ assignee: me.name }) }, 'Assign to me'),
          Object.entries(NEXT[t.status]).map(([to, label]) => h('button', { onclick: change({ status: to }) }, label))),
        isStaff() && ACTIVE.includes(t.status) && h('label', {}, 'Change priority',
          h('select', { onchange: (event) => change({ priority: event.target.value })(event) }, Object.entries(PRIORITY).map(([key, label]) => h('option', { value: key, selected: key === t.priority }, label)))))),
  ];
}

function header(page) {
  const link = (href, label, name) => h('a', { href, 'aria-current': page === name ? 'page' : undefined }, label);
  $('#top').replaceChildren(h('div.bar', {},
    h('a.logo', { href: '#/' }, h('img', { src: 'favicon.svg', alt: '' }), 'Service Desk'),
    h('nav', { 'aria-label': 'Main' }, me && isStaff() && link('#/queue/open', 'Work queue', 'queue'), me && link('#/mine', 'My tickets', 'mine')),
    me && h('div.who', {}, h('span', {}, me.name, ' ', h('small', {}, me.groups.join(', ') || 'employee')),
      auth.people ? h('select', { 'aria-label': 'Switch person', onchange: (event) => auth.signIn(event.target.value) },
        auth.people.map((name) => h('option', { selected: name === me.name }, name)))
        : h('button', { onclick: () => auth.signOut() }, 'Sign out'))));
}

async function render() {
  clearInterval(timer);
  const [, page = '', argument] = location.hash.split('/');
  const name = page || (isStaff() ? 'queue' : 'mine');
  header(name);
  const views = { queue: () => queue(argument), mine, new: newTicket, t: () => ticketView(argument) };
  try {
    const content = await (views[name] ?? mine)();
    $('#main').replaceChildren(...content.flat(9).filter(Boolean));
  } catch (error) {
    $('#main').replaceChildren(h('p.empty', {}, error.message));
  }
  // Keep the queue and its countdowns current without a page reload.
  if (name === 'queue') timer = setInterval(() => { if (!document.hidden) render(); }, 30000);
}

async function start() {
  const config = await (await fetch('config.json')).json();
  auth = config.dev ? new DevAuth(config) : new Auth(config);
  let problem;
  try { await auth.finishSignIn(); } catch (error) { problem = error.message; }
  if (!auth.token) {
    header();
    $('#main').replaceChildren(h('section.welcome', {}, h('h1', {}, 'Something broken, or access missing?'),
      h('p.quiet', {}, problem ?? 'Sign in to open a ticket and follow it until it is solved.'),
      h('button.primary', { onclick: () => auth.signIn() }, 'Sign in')));
    return;
  }
  me = await api('GET', '/me');
  addEventListener('hashchange', async () => { await render(); $('#main').focus(); scrollTo(0, 0); });
  await render();
}

start();
