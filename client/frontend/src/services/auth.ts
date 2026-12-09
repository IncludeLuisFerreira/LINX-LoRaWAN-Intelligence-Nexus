import { api } from './api';

export interface LoginResponse {
  access_token: string;
  token_type?: string;
  expires_in?: number;
}

/**
 * Autentica o usuário via POST /auth/login (credenciais locais).
 * Mantido para compatibilidade; o fluxo principal usa Auth0 (Hosted UI).
 */
export async function login(
  email: string,
  password: string,
): Promise<LoginResponse> {
  const { data } = await api.post<LoginResponse>('/auth/login', {
    email,
    password,
  });

  return data;
}

const TRANSIENT_MAX_AGE_MS = 10 * 60 * 1000;
const STATE_KEY = 'linx.auth0.state';
const NONCE_KEY = 'linx.auth0.nonce';
const VERIFIER_KEY = 'linx.auth0.verifier';
const CREATED_AT_KEY = 'linx.auth0.created_at';

function auth0Domain(): string {
  return (import.meta.env.VITE_AUTH0_DOMAIN ?? '').trim();
}

function auth0ClientId(): string {
  return (import.meta.env.VITE_AUTH0_CLIENT_ID ?? '').trim();
}

function auth0Audience(): string {
  return (import.meta.env.VITE_AUTH0_AUDIENCE ?? '').trim();
}

function auth0Scope(): string {
  return (import.meta.env.VITE_AUTH0_SCOPE ?? 'openid profile email').trim();
}

export function auth0Configured(): boolean {
  return Boolean(auth0Domain() && auth0ClientId());
}

function randomHex(bytes = 16): string {
  const buf = new Uint8Array(bytes);
  crypto.getRandomValues(buf);
  return Array.from(buf, (b) => b.toString(16).padStart(2, '0')).join('');
}

function base64Url(bytes: Uint8Array): string {
  let bin = '';
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
}

async function pkceChallenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest(
    'SHA-256',
    new TextEncoder().encode(verifier),
  );
  return base64Url(new Uint8Array(digest));
}

function storeTransient(state: string, nonce: string, verifier: string): void {
  sessionStorage.setItem(STATE_KEY, state);
  sessionStorage.setItem(NONCE_KEY, nonce);
  sessionStorage.setItem(VERIFIER_KEY, verifier);
  sessionStorage.setItem(CREATED_AT_KEY, String(Date.now()));
}

function readTransient(): {
  state: string;
  nonce: string;
  verifier: string;
} | null {
  const state = sessionStorage.getItem(STATE_KEY);
  const nonce = sessionStorage.getItem(NONCE_KEY);
  const verifier = sessionStorage.getItem(VERIFIER_KEY);
  const createdAt = Number(sessionStorage.getItem(CREATED_AT_KEY) ?? 0);
  if (!state || !nonce || !verifier) return null;
  if (!createdAt || Date.now() - createdAt > TRANSIENT_MAX_AGE_MS) return null;
  return { state, nonce, verifier };
}

export function clearTransientAuth(): void {
  sessionStorage.removeItem(STATE_KEY);
  sessionStorage.removeItem(NONCE_KEY);
  sessionStorage.removeItem(VERIFIER_KEY);
  sessionStorage.removeItem(CREATED_AT_KEY);
}

export function getAuthErrorFromUrl(): string | null {
  return new URLSearchParams(window.location.search).get('auth_error');
}

/** Monta a URL de autorização do Auth0 (PKCE) e guarda state/nonce/verifier. */
export async function buildAuth0LoginUrl(
  redirectTo: string,
  signup = false,
): Promise<string> {
  const domain = auth0Domain();
  const clientId = auth0ClientId();
  if (!domain || !clientId) {
    throw new Error('Auth0 não configurado (VITE_AUTH0_DOMAIN/CLIENT_ID).');
  }

  const state = randomHex(16);
  const nonce = randomHex(16);
  const verifier = randomHex(32);
  const challenge = await pkceChallenge(verifier);
  storeTransient(state, nonce, verifier);

  const url = new URL(`https://${domain}/authorize`);
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('client_id', clientId);
  url.searchParams.set('redirect_uri', redirectTo);
  url.searchParams.set('scope', auth0Scope());
  url.searchParams.set('state', state);
  url.searchParams.set('nonce', nonce);
  url.searchParams.set('code_challenge', challenge);
  url.searchParams.set('code_challenge_method', 'S256');
  const audience = auth0Audience();
  if (audience) url.searchParams.set('audience', audience);
  if (signup) url.searchParams.set('screen_hint', 'signup');
  return url.toString();
}

/** Troca o authorization code do Auth0 por tokens (PKCE). */
export async function exchangeAuth0Code(
  code: string,
  state: string,
  redirectTo: string,
): Promise<LoginResponse> {
  const transient = readTransient();
  if (!transient || transient.state !== state) {
    throw new Error('Estado de login inválido ou expirado.');
  }

  const domain = auth0Domain();
  const clientId = auth0ClientId();
  const body = new URLSearchParams({
    grant_type: 'authorization_code',
    client_id: clientId,
    code,
    code_verifier: transient.verifier,
    redirect_uri: redirectTo,
  });

  const res = await fetch(`https://${domain}/oauth/token`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body,
  });

  if (!res.ok) {
    clearTransientAuth();
    throw new Error('Não foi possível concluir o login com Auth0.');
  }

  const data = (await res.json()) as {
    access_token?: string;
    id_token?: string;
    token_type?: string;
    expires_in?: number;
  };

  // Prefere access_token; alguns tenants retornam id_token utilizável como JWT.
  const token = data.access_token ?? data.id_token;
  if (!token) {
    clearTransientAuth();
    throw new Error('Resposta de autenticação inválida.');
  }

  clearTransientAuth();
  return {
    access_token: token,
    token_type: data.token_type,
    expires_in: data.expires_in,
  };
}
