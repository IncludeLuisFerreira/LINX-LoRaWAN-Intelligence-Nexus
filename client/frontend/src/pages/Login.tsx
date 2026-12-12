import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { useAuth } from '../contexts/AuthContext';
import {
  auth0ConfigError,
  buildAuth0LoginUrl,
  clearLoginRedirect,
  createFakeAccessToken,
  devLoginEnabled,
  fakeAuthEnabled,
  getAuthErrorFromUrl,
  login as loginRequest,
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
  const dev = devLoginEnabled();
  const callbackUrl = `${window.location.origin}/auth/callback`;
  const authError = getAuthErrorFromUrl();
  const configError = auth0ConfigError();
  const configured = configError === null;
  const [allowed] = useState(() => fake || shouldStartLoginRedirect());
  const [loginUrl, setLoginUrl] = useState<string | null>(null);
  const [buildError, setBuildError] = useState<string | null>(configError);
  const [devEmail, setDevEmail] = useState('');
  const [devPassword, setDevPassword] = useState('');
  const [devError, setDevError] = useState<string | null>(null);
  const [devSubmitting, setDevSubmitting] = useState(false);
  const started = useRef(false);
  const blocked =
    !fake &&
    !dev &&
    (!allowed || authError !== null || !configured || buildError !== null);

  useEffect(() => {
    if (!fake || dev) return;
    loginWithToken(createFakeAccessToken());
    clearLoginRedirect();
    navigate('/tenants', { replace: true });
  }, [dev, fake, loginWithToken, navigate]);

  useEffect(() => {
    if (dev || fake || !configured) return;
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
  }, [callbackUrl, configured, dev, fake]);

  useEffect(() => {
    if (blocked || started.current || !loginUrl) return;
    started.current = true;
    markLoginRedirect();
    window.location.replace(loginUrl);
  }, [blocked, loginUrl]);

  async function handleDevSubmit(e: FormEvent<HTMLFormElement>): Promise<void> {
    e.preventDefault();
    if (devSubmitting) return;
    setDevError(null);
    setDevSubmitting(true);
    try {
      const session = await loginRequest(devEmail, devPassword);
      loginWithToken(session.access_token);
      clearLoginRedirect();
      navigate('/tenants', { replace: true });
    } catch (err) {
      if (axios.isAxiosError(err) && err.response?.status === 401) {
        setDevError('E-mail ou senha inválidos.');
      } else if (axios.isAxiosError(err) && !err.response) {
        setDevError('Falha de rede ao contatar o servidor. Tente novamente.');
      } else {
        setDevError('Não foi possível entrar. Tente novamente.');
      }
    } finally {
      setDevSubmitting(false);
    }
  }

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

  if (dev) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 text-slate-100">
        <form
          onSubmit={handleDevSubmit}
          className="w-full max-w-md space-y-4 rounded-2xl border border-slate-800 bg-slate-900 p-8 shadow-xl"
        >
          <div className="space-y-1">
            <h1 className="text-2xl font-bold text-white">Entrar na Linx</h1>
            <p className="text-sm text-slate-400">
              Login local de desenvolvimento (sem Auth0).
            </p>
          </div>

          <div className="space-y-1 text-left">
            <label
              htmlFor="dev-email"
              className="block text-sm font-medium text-slate-300"
            >
              E-mail
            </label>
            <input
              id="dev-email"
              name="email"
              type="email"
              autoComplete="username"
              required
              value={devEmail}
              onChange={(event) => setDevEmail(event.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none focus:border-blue-500"
            />
          </div>

          <div className="space-y-1 text-left">
            <label
              htmlFor="dev-password"
              className="block text-sm font-medium text-slate-300"
            >
              Senha
            </label>
            <input
              id="dev-password"
              name="password"
              type="password"
              autoComplete="current-password"
              required
              value={devPassword}
              onChange={(event) => setDevPassword(event.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none focus:border-blue-500"
            />
          </div>

          {devError ? (
            <p role="alert" className="text-sm font-medium text-red-400">
              {devError}
            </p>
          ) : null}

          <button
            type="submit"
            disabled={devSubmitting}
            className="w-full rounded-lg border border-blue-500 bg-blue-600 py-2.5 text-sm font-semibold text-white transition hover:bg-blue-500 disabled:opacity-60"
          >
            {devSubmitting ? 'Entrando…' : 'Entrar'}
          </button>
        </form>
      </div>
    );
  }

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
