import { api } from './api';
import { isTokenExpired } from '../utils/jwt';

export interface LoginResponse {
  access_token: string;
  token_type?: string;
  expires_in?: number;
}

/**
 * Autentica o usuário via POST /auth/login (credenciais locais).
 * Mantido para compatibilidade com ambientes que ainda usam login local;
 * a entrada principal do client é o Auth0 (Hosted UI + PKCE).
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

export const LOGOUT_TIMEOUT_MS = 5_000;

/**
 * Invalida o refresh token no backend (apaga o cookie httpOnly). Best-effort:
 * o chamador deve limpar o estado local mesmo se esta requisição falhar. O
 * timeout limita a espera quando quem chama precisa serializar um novo login
 * para não apagar o cookie recém-emitido.
 */
export async function logout(): Promise<void> {
  await api.post('/auth/logout', undefined, {
    timeout: LOGOUT_TIMEOUT_MS,
    // Anti-CSRF exigido pelo backend (#296): formulários cross-site não
    // conseguem definir este header.
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
  });
}

const TRANSIENT_MAX_AGE_MS = 10 * 60 * 1000;
const STATE_KEY = 'linx.auth0.state';
const NONCE_KEY = 'linx.auth0.nonce';
const VERIFIER_KEY = 'linx.auth0.verifier';
const CREATED_AT_KEY = 'linx.auth0.created_at';
const LAST_REDIRECT_KEY = 'linx.login-redirect-at';
export const LOGIN_REDIRECT_THROTTLE_MS = 60_000;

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

/**
 * Variáveis obrigatórias para o login Auth0.
 *
 * A audience é obrigatória: sem ela o Auth0 emite access token opaco (não
 * JWT) e a validade (`exp`) não pode ser verificada. O backend também exige
 * a mesma audience para validar o access token emitido para a API.
 */
export function missingAuth0Config(): string[] {
  const missing: string[] = [];
  if (!auth0Domain()) missing.push('VITE_AUTH0_DOMAIN');
  if (!auth0ClientId()) missing.push('VITE_AUTH0_CLIENT_ID');
  if (!auth0Audience()) missing.push('VITE_AUTH0_AUDIENCE');
  return missing;
}

export function auth0ConfigError(): string | null {
  const missing = missingAuth0Config();
  if (missing.length === 0) return null;
  return `Auth0 não configurado (defina ${missing.join(', ')}).`;
}

export function auth0Configured(): boolean {
  return missingAuth0Config().length === 0;
}

/** Throttle do redirect automático para a Hosted UI. */
export function shouldStartLoginRedirect(now = Date.now()): boolean {
  try {
    const last = Number(sessionStorage.getItem(LAST_REDIRECT_KEY) ?? 0);
    return now - last > LOGIN_REDIRECT_THROTTLE_MS;
  } catch {
    return false;
  }
}

export function markLoginRedirect(now = Date.now()): void {
  try {
    sessionStorage.setItem(LAST_REDIRECT_KEY, String(now));
  } catch {
    // storage indisponível: sem redirect automático
  }
}

export function clearLoginRedirect(): void {
  try {
    sessionStorage.removeItem(LAST_REDIRECT_KEY);
  } catch {
    // storage indisponível: nada a limpar
  }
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

/**
 * Evita gerar/persistir state+verifier duas vezes quando o effect do
 * StrictMode (ou um remount) chama a função de novo antes da primeira
 * promise resolver. Sem isso, a URL usada podia não corresponder ao
 * transient persistido ("Estado de login inválido" intermitente).
 *
 * A chave inclui `redirectTo`/`signup` para que o link de cadastro não
 * reutilize por engano a URL de login enquanto ela ainda está sendo montada.
 */
const pendingLoginUrls = new Map<string, Promise<string>>();

/** Monta a URL de autorização do Auth0 (PKCE) e guarda state/nonce/verifier. */
export function buildAuth0LoginUrl(
  redirectTo: string,
  signup = false,
): Promise<string> {
  const key = `${redirectTo}|${signup ? 'signup' : 'login'}`;
  const pending = pendingLoginUrls.get(key);
  if (pending) return pending;

  const request = buildAuth0LoginUrlInternal(redirectTo, signup).finally(() => {
    pendingLoginUrls.delete(key);
  });
  pendingLoginUrls.set(key, request);
  return request;
}

async function buildAuth0LoginUrlInternal(
  redirectTo: string,
  signup: boolean,
): Promise<string> {
  const configError = auth0ConfigError();
  if (configError) throw new Error(configError);

  const state = randomHex(16);
  const nonce = randomHex(16);
  const verifier = randomHex(32);
  const challenge = await pkceChallenge(verifier);
  try {
    storeTransient(state, nonce, verifier);
  } catch {
    throw new Error(
      'Não foi possível iniciar o login (storage do navegador indisponível).',
    );
  }

  const url = new URL(`https://${auth0Domain()}/authorize`);
  url.searchParams.set('response_type', 'code');
  url.searchParams.set('client_id', auth0ClientId());
  url.searchParams.set('redirect_uri', redirectTo);
  url.searchParams.set('scope', auth0Scope());
  url.searchParams.set('audience', auth0Audience());
  url.searchParams.set('state', state);
  url.searchParams.set('nonce', nonce);
  url.searchParams.set('code_challenge', challenge);
  url.searchParams.set('code_challenge_method', 'S256');
  if (signup) url.searchParams.set('screen_hint', 'signup');
  return url.toString();
}

/**
 * Troca o authorization code do Auth0 por um access JWT da plataforma.
 *
 * A troca acontece no identity_api (server-side), que valida o id_token e o
 * nonce e emite o token que o control_api já sabe validar. O browser nunca
 * recebe/usar o id_token do Auth0 como bearer da API.
 */
export async function exchangeAuth0Code(
  code: string,
  state: string,
  redirectTo: string,
): Promise<LoginResponse> {
  const transient = readTransient();
  if (!transient || transient.state !== state) {
    clearTransientAuth();
    throw new Error('Estado de login inválido ou expirado.');
  }

  try {
    const { data } = await api.post<LoginResponse>(
      '/auth/auth0/exchange',
      {
        code,
        code_verifier: transient.verifier,
        nonce: transient.nonce,
        redirect_uri: redirectTo,
      },
      { timeout: 15_000 },
    );

    const token =
      typeof data.access_token === 'string' ? data.access_token : '';
    if (!token || isTokenExpired(token)) {
      throw new Error('Resposta de autenticação inválida.');
    }
    return data;
  } finally {
    clearTransientAuth();
  }
}

/** URL de logout do Auth0; `returnTo` precisa estar em Allowed Logout URLs. */
export function buildAuth0LogoutUrl(returnTo: string): string | null {
  const domain = auth0Domain();
  const clientId = auth0ClientId();
  if (!domain || !clientId) return null;

  const url = new URL(`https://${domain}/v2/logout`);
  url.searchParams.set('client_id', clientId);
  url.searchParams.set('returnTo', returnTo);
  return url.toString();
}

/**
 * Login local de desenvolvimento (sem Auth0/Cognito).
 *
 * Diferente de `fakeAuthEnabled`, NÃO exige mocks: o formulário chama o
 * backend real (`POST /api/v1/auth/login`) e recebe um JWT assinado pelo
 * `identity_api`. Nunca habilite em produção.
 */
export function devLoginEnabled(): boolean {
  return import.meta.env.VITE_DEV_LOGIN === 'true';
}

/** Token sintético para demo offline (VITE_AUTH_FAKE=true + mocks). */
export function fakeAuthEnabled(): boolean {
  return (
    import.meta.env.VITE_AUTH_FAKE === 'true' &&
    import.meta.env.VITE_ENABLE_MOCKS === 'true'
  );
}

export function createFakeAccessToken(): string {
  const encode = (value: object) =>
    btoa(JSON.stringify(value))
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '');

  const header = encode({ alg: 'none', typ: 'JWT' });
  const payload = encode({
    sub: 'mock-user',
    email: 'demo@linx.local',
    type: 'access',
    permissions: [
      'tenant:read',
      'application:read',
      'device:read',
      'device:create',
      'telemetry:read',
      'user:read',
      'user:create',
      'user:update',
      'user:delete',
    ],
    exp: Math.floor(Date.now() / 1000) + 60 * 60,
  });

  return `${header}.${payload}.mock-signature`;
}
