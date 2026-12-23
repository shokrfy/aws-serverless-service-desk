// Started by `python scripts/gameday.py load`, which passes the site address and two short-lived tokens.
import http from 'k6/http';
import { Counter, Rate } from 'k6/metrics';

const officeErrors = new Rate('office_errors');
const floodErrors = new Rate('flood_errors');
const refused = new Counter('refused');

export const options = {
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
  scenarios: {
    // About 30 requests per second: far more than one company's service desk ever sees.
    office: {
      executor: 'ramping-arrival-rate', exec: 'office', startRate: 2, timeUnit: '1s', preAllocatedVUs: 40,
      stages: [{ target: 30, duration: '45s' }, { target: 30, duration: '90s' }],
    },
    // Four times the API Gateway limit.
    flood: { executor: 'constant-arrival-rate', exec: 'flood', rate: 200, timeUnit: '1s', duration: '20s', startTime: '150s', preAllocatedVUs: 100 },
  },
  thresholds: {
    office_errors: ['rate<0.005'],
    flood_errors: ['rate<0.005'],
    refused: ['count>0'],
    'http_req_duration{scenario:office}': ['p(95)<1000'],
    'http_reqs{scenario:office}': ['count>0'],
    'http_reqs{scenario:flood}': ['count>0'],
  },
};

const as = (token) => ({ headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' } });
const employee = as(__ENV.EMPLOYEE);
const agent = as(__ENV.AGENT);
const api = `${__ENV.SITE}/api`;

export function office() {
  const dice = Math.random();
  let answer;
  if (dice < 0.15) {
    answer = http.post(`${api}/tickets`, JSON.stringify({ title: 'Load test', description: 'k6', priority: 'P4' }), employee);
  } else if (dice < 0.6) answer = http.get(`${api}/tickets`, employee);
  else if (dice < 0.9) answer = http.get(`${api}/tickets?status=open`, agent);
  else answer = http.get(`${api}/me`, employee);
  officeErrors.add(answer.status < 200 || answer.status > 299);
}

export function flood() {
  const { status } = http.get(`${api}/me`, employee);
  if (status === 429) refused.add(1);
  floodErrors.add(status === 0 || status >= 500);
}

export const handleSummary = (data) => ({ [__ENV.OUT]: JSON.stringify(data) });
