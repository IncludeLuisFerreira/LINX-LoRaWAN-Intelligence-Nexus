import { useEffect, type ReactNode } from 'react';
import { Navigate } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import { isTokenExpired } from '../utils/jwt';
import { Spinner } from './ui/Spinner';

interface AuthGuardProps {
  children: ReactNode;
}

/**
 * Protege rotas autenticadas: sem token ou com token expirado, redireciona
 * para /login. A expiração é verificada decodificando o `exp` do JWT.
 */
export function AuthGuard({ children }: AuthGuardProps) {
  const { accessToken, isInitializing, logout } = useAuth();
  const expired = !accessToken || isTokenExpired(accessToken);

  useEffect(() => {
    if (accessToken && expired) {
      logout();
    }
  }, [accessToken, expired, logout]);

  // Enquanto o refresh inicial corre, não decide o redirect (sem flicker).
  if (isInitializing) {
    return (
      <div className="flex h-screen items-center justify-center">
        <Spinner size="lg" />
      </div>
    );
  }

  if (expired) {
    return <Navigate to="/login" replace />;
  }

  return <>{children}</>;
}
