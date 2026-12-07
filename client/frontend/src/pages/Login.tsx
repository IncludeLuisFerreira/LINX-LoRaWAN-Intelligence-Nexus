import { useEffect, useState } from 'react';
import { buildCognitoLoginUrl } from '../services/auth';

/**
 * Entrada de autenticação: em vez de um segundo formulário local, encaminha
 * direto para a Hosted UI do Cognito. O throttle de 60s em `sessionStorage`
 * evita loop de redirecionamento quando o callback falha (ex.: code inválido)
 * — nesse caso a página oferece o link manual.
 */
const REDIRECT_THROTTLE_MS = 60_000;
const LAST_REDIRECT_KEY = 'linx.login-redirect-at';

function shouldRedirect(): boolean {
  try {
    const last = Number(sessionStorage.getItem(LAST_REDIRECT_KEY) ?? 0);
    return Date.now() - last > REDIRECT_THROTTLE_MS;
  } catch {
    return true;
  }
}

function markRedirect(): void {
  try {
    sessionStorage.setItem(LAST_REDIRECT_KEY, String(Date.now()));
  } catch {
    // sessionStorage indisponível (modo privado): segue sem throttle.
  }
}

export default function Login() {
  const callbackUrl = `${window.location.origin}/auth/callback`;
  const loginUrl = buildCognitoLoginUrl(callbackUrl);
  const [allowed] = useState(shouldRedirect);
  const blocked = !allowed;

  useEffect(() => {
    if (!allowed) return;
    markRedirect();
    window.location.replace(loginUrl);
  }, [allowed, loginUrl]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 text-slate-100">
      <div className="w-full max-w-md space-y-6 rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center shadow-xl">
        <div>
          <h1 className="text-3xl font-bold text-white">Entrar na Linx</h1>
          <p className="mt-2 text-sm text-slate-400">
            {blocked
              ? 'Não foi possível concluir o login automático.'
              : 'Redirecionando para o login…'}
          </p>
        </div>

        <a
          href={loginUrl}
          className="block w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 text-center text-sm font-semibold text-slate-100 transition hover:border-blue-500 hover:text-white"
        >
          Entrar com Cognito
        </a>

        <p className="text-center text-sm text-slate-400">
          Não tem conta?{' '}
          <a
            href={buildCognitoLoginUrl(callbackUrl, true)}
            className="font-semibold text-blue-400 transition hover:text-blue-300"
          >
            Criar conta
          </a>
        </p>
      </div>
    </div>
  );
}
