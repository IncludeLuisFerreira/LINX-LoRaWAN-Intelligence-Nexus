import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { z } from 'zod';
import { useAuth } from '../contexts/AuthContext';
import { getErrorMessage } from '../services/api';
import { buildCognitoLoginUrl } from '../services/auth';

const loginSchema = z.object({
  email: z
    .string()
    .min(1, 'O e-mail é obrigatório')
    .email('Formato de e-mail inválido'),
  password: z.string().min(1, 'A senha é obrigatória'),
});

type LoginFormInputs = z.infer<typeof loginSchema>;

export default function Login() {
  const navigate = useNavigate();
  const { login } = useAuth();
  const [authError, setAuthError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<LoginFormInputs>({
    resolver: zodResolver(loginSchema),
  });

  const onSubmit = async (data: LoginFormInputs) => {
    setAuthError(null);
    setLoading(true);

    try {
      await login(data.email, data.password);
      navigate('/orgs');
    } catch (err) {
      setAuthError(getErrorMessage(err, 'Ocorreu um erro ao fazer login.'));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4 text-slate-100">
      <div className="w-full max-w-md space-y-6 rounded-2xl border border-slate-800 bg-slate-900 p-8 shadow-xl">
        <div className="text-center">
          <h1 className="text-3xl font-bold text-white">Entrar na Linx</h1>
          <p className="mt-2 text-sm text-slate-400">
            Digite suas credenciais para acessar o painel
          </p>
        </div>

        {authError && (
          <div className="rounded-lg bg-red-500/10 border border-red-500/20 p-3 text-sm text-red-400 text-center">
            {authError}
          </div>
        )}

        <a
          href={buildCognitoLoginUrl(
            `${window.location.origin}/auth/callback`,
          )}
          className="block w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 text-center text-sm font-semibold text-slate-100 transition hover:border-blue-500 hover:text-white"
        >
          Entrar com Cognito
        </a>

        <p className="text-center text-sm text-slate-400">
          Não tem conta?{' '}
          <a
            href={buildCognitoLoginUrl(
              `${window.location.origin}/auth/callback`,
              true,
            )}
            className="font-semibold text-blue-400 transition hover:text-blue-300"
          >
            Criar conta
          </a>
        </p>

        <div className="flex items-center gap-3 text-xs uppercase tracking-wide text-slate-500">
          <span className="h-px flex-1 bg-slate-800" />
          ou
          <span className="h-px flex-1 bg-slate-800" />
        </div>

        <form
          noValidate
          onSubmit={handleSubmit(onSubmit)}
          className="space-y-4"
        >
          <div>
            <label
              htmlFor="email"
              className="block text-sm font-medium text-slate-300 mb-1"
            >
              E-mail
            </label>
            <input
              id="email"
              type="email"
              {...register('email')}
              placeholder="seu@email.com"
              className="w-full rounded-lg border border-slate-800 bg-slate-950 px-4 py-2.5 text-sm text-slate-100 placeholder-slate-500 focus:border-blue-500 focus:outline-none"
            />
            {errors.email && (
              <span className="mt-1 block text-xs text-red-400">
                {errors.email.message}
              </span>
            )}
          </div>

          <div>
            <label
              htmlFor="password"
              className="block text-sm font-medium text-slate-300 mb-1"
            >
              Senha
            </label>
            <input
              id="password"
              type="password"
              {...register('password')}
              placeholder="••••••••"
              className="w-full rounded-lg border border-slate-800 bg-slate-950 px-4 py-2.5 text-sm text-slate-100 placeholder-slate-500 focus:border-blue-500 focus:outline-none"
            />
            {errors.password && (
              <span className="mt-1 block text-xs text-red-400">
                {errors.password.message}
              </span>
            )}
          </div>

          <button
            type="submit"
            disabled={loading}
            className="w-full rounded-lg bg-blue-600 py-2.5 text-sm font-semibold text-white transition hover:bg-blue-500 disabled:opacity-50"
          >
            {loading ? 'Entrando...' : 'Entrar'}
          </button>
        </form>
      </div>
    </div>
  );
}
