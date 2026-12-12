import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { getErrorMessage } from '../services/api';
import { clearLoginRedirect, exchangeAuth0Code } from '../services/auth';
import { tenantService } from '../services/tenant';

async function resolvePostLoginDestination(): Promise<string> {
  try {
    const tenants = await tenantService.list();
    if (tenants.length === 0) {
      return '/onboarding';
    }
  } catch (err) {
    // Falha ao listar tenants não pode prender o usuário na tela de callback.
    console.error('Falha ao resolver tenant pós-login:', err);
  }
  return '/tenants';
}

export default function AuthCallback() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { loginWithToken } = useAuth();
  const code = params.get('code');
  const state = params.get('state');
  const oauthError = params.get('error');
  const authError = params.get('auth_error');
  const [error, setError] = useState<string | null>(
    oauthError || authError
      ? `Não foi possível concluir o login (${oauthError ?? authError}).`
      : code && state
        ? null
        : 'Resposta de login inválida (code/state ausente).',
  );
  const started = useRef(false);

  const retryHref = `/login?auth_error=${encodeURIComponent(
    oauthError ?? authError ?? 'callback_failed',
  )}`;

  useEffect(() => {
    if (started.current || !code || !state || oauthError || authError) return;
    started.current = true;

    // Remove code/state da URL antes da troca para não deixá-los no histórico.
    window.history.replaceState({}, '', window.location.pathname);

    const redirectTo = `${window.location.origin}/auth/callback`;
    exchangeAuth0Code(code, state, redirectTo)
      .then(async (session) => {
        loginWithToken(session.access_token);
        // Um login bem-sucedido libera o próximo redirect automático: sem
        // isso, um novo login logo após o logout cairia no throttle.
        clearLoginRedirect();
        navigate(await resolvePostLoginDestination(), { replace: true });
      })
      .catch((err) => {
        setError(
          getErrorMessage(err, 'Não foi possível concluir o login com Auth0.'),
        );
      });
  }, [code, state, oauthError, authError, loginWithToken, navigate]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 text-slate-100">
      <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center shadow-xl">
        {error ? (
          <>
            <h1 className="text-xl font-bold text-white">Falha no login</h1>
            <p className="mt-2 text-sm text-red-400">{error}</p>
            <button
              type="button"
              onClick={() => navigate(retryHref, { replace: true })}
              className="mt-5 w-full rounded-lg bg-blue-600 py-2.5 text-sm font-semibold text-white transition hover:bg-blue-500"
            >
              Voltar para o login
            </button>
          </>
        ) : (
          <>
            <h1 className="text-xl font-bold text-white">Concluindo login…</h1>
            <p className="mt-2 text-sm text-slate-400">
              Validando a sessão com o Auth0.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
