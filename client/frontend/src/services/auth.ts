import { api } from './api';

export interface LoginResponse {
  access_token: string;
  token_type?: string;
  expires_in?: number;
}

/**
 * Autentica o usuário via POST /auth/login.
 *
 * O backend devolve o `access_token` no corpo (mantido apenas em memória pelo
 * AuthContext) e define o `refresh_token` em um cookie httpOnly. O cookie é
 * gerenciado pelo navegador; JavaScript não deve (nem consegue) lê-lo.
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

/** Base das rotas server-side de Cognito (CloudFront/identity_api). */
export function authBaseUrl(): string {
  return import.meta.env.VITE_AUTH_URL ?? '/api/auth';
}

export const LOGOUT_TIMEOUT_MS = 5_000;

/**
 * Invalida o refresh token no backend (apaga o cookie httpOnly). Best-effort:
 * o chamador deve limpar o estado local mesmo se esta requisição falhar. O
 * timeout limita a espera quando quem chama precisa serializar um novo login
 * para não apagar o cookie recém-emitido.
 */
export async function logout(): Promise<void> {
  await api.post('/auth/logout', undefined, { timeout: LOGOUT_TIMEOUT_MS });
}

/** URL da Hosted UI via identity_api; volta para `redirectTo` com um code. */
export function buildCognitoLoginUrl(
  redirectTo: string,
  signup = false,
): string {
  const url = new URL(`${authBaseUrl()}/login`, window.location.origin);
  url.searchParams.set('mode', 'platform');
  url.searchParams.set('redirect_to', redirectTo);
  if (signup) {
    url.searchParams.set('signup', '1');
  }
  return url.toString();
}

/** Troca o code de curta duração do callback por um JWT próprio. */
export async function exchangeCognitoCode(
  code: string,
): Promise<LoginResponse> {
  const { data } = await api.post<LoginResponse>('/auth/cognito/exchange', {
    code,
  });
  return data;
}
