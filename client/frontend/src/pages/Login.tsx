import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import {
  auth0ConfigError,
  buildAuth0LoginUrl,
  clearLoginRedirect,
  createFakeAccessToken,
  fakeAuthEnabled,
  getAuthErrorFromUrl,
  markLoginRedirect,
  shouldStartLoginRedirect,
} from '../services/auth';

/**
 * Entrada de autenticação do client: redireciona para a Hosted UI do Auth0
 * (Authorization Code + PKCE). O throttle em sessionStorage evita loop quando
 * o callback falha; se o storage estiver indisponível, falha fechado.
 *
 * `VITE_AUTH_FAKE=true` + `VITE_ENABLE_MOCKS=true` permite a demo offline sem
 * um tenant Auth0 real: cria um token sintético só em memória e entra direto.
 */
export default function Login() {
  const navigate = useNavigate();
  const { loginWithToken } = useAuth();
  const fake = fakeAuthEnabled();
  const callbackUrl = `${window.location.origin}/auth/callback`;
  const authError = getAuthErrorFromUrl();
  const configError = auth0ConfigError();
  const configured = configError === null;
  const [allowed] = useState(() => fake || shouldStartLoginRedirect());
  const [loginUrl, setLoginUrl] = useState<string | null>(null);
  const [buildError, setBuildError] = useState<string | null>(configError);
  const started = useRef(false);
  const blocked =
    !fake &&
    (!allowed || authError !== null || !configured || buildError !== null);

  useEffect(() => {
    if (!fake) return;
    loginWithToken(createFakeAccessToken());
    clearLoginRedirect();
    navigate('/tenants', { replace: true });
  }, [fake, loginWithToken, navigate]);

  useEffect(() => {
    if (fake || !configured) return;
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
  }, [callbackUrl, configured, fake]);

  useEffect(() => {
    if (blocked || started.current || !loginUrl) return;
    started.current = true;
    markLoginRedirect();
    window.location.replace(loginUrl);
  }, [blocked, loginUrl]);

  async function handleSignupClick(e: {
    preventDefault: () => void;
  }): Promise<void> {
    e.preventDefault();
    try {
      const url = await buildAuth0LoginUrl(callbackUrl, true);
      markLoginRedirect();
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

        {configured && !fake && (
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
