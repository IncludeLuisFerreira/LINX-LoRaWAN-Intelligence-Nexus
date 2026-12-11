import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useNavigate } from 'react-router-dom';
import {
  login as loginRequest,
  logout as logoutRequest,
  type LoginResponse,
} from '../services/auth';
import {
  clearAccessToken,
  invalidateRefresh,
  refreshAccessToken,
  setAccessToken,
  setTokenRefreshedHandler,
  setUnauthorizedHandler,
} from '../services/api';
import { decodeToken, getPermissions } from '../utils/jwt';

interface AuthContextValue {
  accessToken: string | null;
  /** `true` até a tentativa inicial de refresh terminar (evita flicker de login). */
  isInitializing: boolean;
  isAuthenticated: boolean;
  permissions: string[];
  /** `sub` do JWT — identifica o usuário autenticado (ex.: guard de auto-desativação). */
  userId: string | null;
  /** Claim `email` do JWT, quando presente. */
  email: string | null;
  login: (email: string, password: string) => Promise<LoginResponse>;
  loginWithToken: (accessToken: string) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined);

/** Rotas onde não há sessão a restaurar (login) ou o Cognito define a sessão. */
function isPublicAuthRoute(): boolean {
  const pathname = window.location.pathname;
  return pathname === '/login' || pathname === '/auth/callback';
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  // O access token é mantido somente em memória (estado do React + módulo api).
  // No reload, o cookie httpOnly de refresh restaura a sessão na montagem.
  const [accessToken, setToken] = useState<string | null>(null);
  const [isInitializing, setIsInitializing] = useState(
    () => !isPublicAuthRoute(),
  );
  // Logout do backend é best-effort e pode estar em voo; um login novo espera
  // por ele para não apagar o cookie de refresh recém-emitido.
  const pendingLogoutRef = useRef<Promise<void> | null>(null);

  const login = useCallback(async (email: string, password: string) => {
    const pendingLogout = pendingLogoutRef.current;
    if (pendingLogout) await pendingLogout;

    const session = await loginRequest(email, password);

    // Um login novo invalida qualquer refresh antigo em voo (evita que a
    // resposta atrasada sobrescreva a sessão recém-criada).
    invalidateRefresh();
    setAccessToken(session.access_token);
    setToken(session.access_token);

    return session;
  }, []);

  const loginWithToken = useCallback((accessToken: string) => {
    invalidateRefresh();
    setAccessToken(accessToken);
    setToken(accessToken);
  }, []);

  const logout = useCallback(() => {
    // Invalida refresh em voo e limpa o token imediatamente; o POST de logout
    // é best-effort (cookie httpOnly) e não bloqueia a UI.
    clearAccessToken();
    invalidateRefresh();
    setToken(null);

    const pending = logoutRequest()
      .catch(() => {
        // Sem backend disponível o estado local já está limpo.
      })
      .finally(() => {
        if (pendingLogoutRef.current === pending) {
          pendingLogoutRef.current = null;
        }
      });
    pendingLogoutRef.current = pending;
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      logout();
      navigate('/login', { replace: true });
    });

    return () => {
      setUnauthorizedHandler(null);
    };
  }, [logout, navigate]);

  // Mantém o estado React em sincronia quando o interceptor renova o token.
  useEffect(() => {
    setTokenRefreshedHandler((token) => setToken(token));

    return () => {
      setTokenRefreshedHandler(null);
    };
  }, []);

  // Restaura a sessão no reload usando o cookie httpOnly. A Promise é
  // compartilhada (single-flight) e o flag evita setState após o cleanup do
  // StrictMode. Rotas públicas de auth não tentam refresh: em /login não há
  // sessão a restaurar e em /auth/callback o exchange do Cognito é quem define
  // a sessão (um refresh concorrente poderia vencer a corrida com o code).
  useEffect(() => {
    if (isPublicAuthRoute()) return;

    let cancelled = false;

    refreshAccessToken()
      .then((token) => {
        if (!cancelled) setToken(token);
      })
      .catch(() => {
        // Sem cookie válido: permanece deslogado; o AuthGuard redireciona.
      })
      .finally(() => {
        if (!cancelled) setIsInitializing(false);
      });

    return () => {
      cancelled = true;
    };
  }, []);

  // As permissões vêm da claim `permissions` do access token (RBAC).
  const permissions = useMemo(
    () => (accessToken ? getPermissions(accessToken) : []),
    [accessToken],
  );

  // A identidade vem do JWT (claims `sub` e `email`), sem estado adicional.
  const identity = useMemo(() => {
    const payload = accessToken ? decodeToken(accessToken) : null;
    return {
      userId: typeof payload?.sub === 'string' ? payload.sub : null,
      email: typeof payload?.email === 'string' ? payload.email : null,
    };
  }, [accessToken]);

  const value = useMemo<AuthContextValue>(
    () => ({
      accessToken,
      isInitializing,
      isAuthenticated: Boolean(accessToken),
      permissions,
      ...identity,
      login,
      loginWithToken,
      logout,
    }),
    [
      accessToken,
      isInitializing,
      permissions,
      identity,
      login,
      loginWithToken,
      logout,
    ],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// oxlint-disable-next-line react/only-export-components -- hook exposto junto do provider
export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error('useAuth deve ser usado dentro de um AuthProvider.');
  }

  return context;
}
