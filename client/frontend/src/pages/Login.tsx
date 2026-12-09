import { useEffect, useRef, useState } from 'react';
import {
  auth0Configured,
  buildAuth0LoginUrl,
  getAuthErrorFromUrl,
} from '../services/auth';

/**
 * Entrada de autenticação: redireciona para a Hosted UI do Auth0 (PKCE).
 * Throttle de 60s em sessionStorage evita loop quando o callback falha.
 * Se o storage estiver indisponível, falha fechado (sem redirect automático).
 */
const REDIRECT_THROTTLE_MS = 60_000;
const LAST_REDIRECT_KEY = 'linx.login-redirect-at';

function shouldRedirect(): boolean {
  try {
    const last = Number(sessionStorage.getItem(LAST_REDIRECT_KEY) ?? 0);
    return Date.now() - last > REDIRECT_THROTTLE_MS;
  } catch {
    return false;
  }
}

function markRedirect(): void {
  try {
    sessionStorage.setItem(LAST_REDIRECT_KEY, String(Date.now()));
  } catch {
    // storage indisponível: sem redirect automático
  }
}

export default function Login() {
  const callbackUrl = `${window.location.origin}/auth/callback`;
  const authError = getAuthErrorFromUrl();
  const configured = auth0Configured();
  const [allowed] = useState(shouldRedirect);
  const [loginUrl, setLoginUrl] = useState<string | null>(null);
  const [buildError, setBuildError] = useState<string | null>(
    configured
      ? null
      : 'Auth0 não configurado (defina VITE_AUTH0_DOMAIN e VITE_AUTH0_CLIENT_ID).',
  );
  const started = useRef(false);
  const blocked =
    !allowed || authError !== null || !configured || buildError !== null;

  useEffect(() => {
    if (!configured) return;
    let active = true;
    void buildAuth0LoginUrl(callbackUrl, false)
      .then((url) => {
        if (active) setLoginUrl(url);
      })
      .catch((err) => {
        if (active) {
          setBuildError(
            err instanceof Error ? err.message : 'Falha ao iniciar login.',
          );
        }
      });
    return () => {
      active = false;
    };
  }, [callbackUrl, configured]);

  useEffect(() => {
    if (blocked || started.current || !loginUrl) return;
    started.current = true;
    markRedirect();
    window.location.replace(loginUrl);
  }, [blocked, loginUrl]);

  async function handleSignupClick(e: {
    preventDefault: () => void;
  }): Promise<void> {
    e.preventDefault();
    try {
      const url = await buildAuth0LoginUrl(callbackUrl, true);
      markRedirect();
      window.location.assign(url);
    } catch (err) {
      setBuildError(
        err instanceof Error ? err.message : 'Falha ao iniciar cadastro.',
      );
    }
  }

  const message = authError
    ? `Não foi possível concluir o login (${authError}).`
    : buildError
      ? buildError
      : !allowed
        ? 'Não foi possível concluir o login automático.'
        : 'Redirecionando para o login…';

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 text-slate-100">
      <div className="w-full max-w-md space-y-6 rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center shadow-xl">
        <div>
          <h1 className="text-3xl font-bold text-white">Entrar na Linx</h1>
          <p
            role="status"
            aria-live="polite"
            className="mt-2 text-sm text-slate-400"
          >
            {message}
          </p>
        </div>

        {loginUrl ? (
          <a
            href={loginUrl}
            className="block w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 text-center text-sm font-semibold text-slate-100 transition hover:border-blue-500 hover:text-white"
          >
            Entrar com Auth0
          </a>
        ) : (
          <span className="block w-full rounded-lg border border-slate-800 bg-slate-950 py-2.5 text-center text-sm font-semibold text-slate-500">
            Entrar com Auth0
          </span>
        )}

        {configured && (
          <p className="text-center text-sm text-slate-400">
            Não tem conta?{' '}
            <a
              href="#signup"
              onClick={(e) => void handleSignupClick(e)}
              className="font-semibold text-blue-400 transition hover:text-blue-300"
            >
              Criar conta
            </a>
          </p>
        )}
      </div>
    </div>
  );
}
