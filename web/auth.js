// Sign-in with Cognito: authorization code flow with PKCE. There is no secret in this file, and there must never be one.
const base64url = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes)))
  .replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
const random = () => base64url(crypto.getRandomValues(new Uint8Array(32)));
const home = () => `${location.origin}/`;

export class Auth {
  constructor(config) { this.config = config; }

  get token() {
    const saved = JSON.parse(sessionStorage.getItem('session') ?? 'null');
    return saved && saved.until > Date.now() ? saved.token : null;
  }

  async signIn() {
    const verifier = random(), state = random();
    sessionStorage.setItem('pkce', JSON.stringify({ verifier, state, back: location.hash }));
    const challenge = base64url(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier)));
    location.assign(`https://${this.config.authHost}/oauth2/authorize?${new URLSearchParams({
      response_type: 'code', client_id: this.config.clientId, redirect_uri: home(), scope: 'openid',
      state, code_challenge: challenge, code_challenge_method: 'S256',
    })}`);
  }

  // Runs on every page load. Does nothing unless Cognito has just sent the browser back with a code.
  async finishSignIn() {
    const query = new URLSearchParams(location.search);
    if (!query.has('code')) return;
    const pkce = JSON.parse(sessionStorage.getItem('pkce') ?? '{}');
    sessionStorage.removeItem('pkce');
    history.replaceState(null, '', `/${pkce.back ?? ''}`);
    if (!pkce.state || pkce.state !== query.get('state')) throw new Error('Sign-in was interrupted. Try again.');
    const answer = await fetch(`https://${this.config.authHost}/oauth2/token`, {
      method: 'POST',
      body: new URLSearchParams({
        grant_type: 'authorization_code', client_id: this.config.clientId, redirect_uri: home(),
        code: query.get('code'), code_verifier: pkce.verifier,
      }),
    });
    if (!answer.ok) throw new Error('Sign-in failed. Try again.');
    const { access_token: token, expires_in: seconds } = await answer.json();
    sessionStorage.setItem('session', JSON.stringify({ token, until: Date.now() + (seconds - 30) * 1000 }));
  }

  signOut() {
    sessionStorage.clear();
    location.assign(`https://${this.config.authHost}/logout?${new URLSearchParams({
      client_id: this.config.clientId, logout_uri: home(),
    })}`);
  }
}

// Used only by dev/server.py, which has no Cognito: pick who you want to be.
export class DevAuth {
  constructor(config) { this.people = config.dev; }
  get token() { return sessionStorage.getItem('dev'); }
  signIn(name = this.people[0]) { sessionStorage.setItem('dev', name); location.reload(); }
  async finishSignIn() {}
  signOut() { sessionStorage.clear(); location.reload(); }
}
