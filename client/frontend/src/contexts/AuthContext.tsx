import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import { useNavigate } from 'react-router-dom';
import { login as loginRequest, type LoginResponse } from '../services/auth';
import {
  clearAccessToken,
  getAccessTokenSnapshot,
  setAccessToken,
  setUnauthorizedHandler,
  subscribeAccessToken,
} from '../services/api';
import { decodeToken, getPermissions } from '../utils/jwt';

interface AuthContextValue {
  accessToken: string | null;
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

export function AuthProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  // O access token é mantido somente em memória e `services/api.ts` é a fonte
  // única de verdade; aqui apenas observamos o snapshot do módulo.
  // Recarregar a página encerra a sessão até um refresh futuro via cookie.
  const accessToken = useSyncExternalStore(
    subscribeAccessToken,
    getAccessTokenSnapshot,
    getAccessTokenSnapshot,
  );

  const login = useCallback(async (email: string, password: string) => {
    const session = await loginRequest(email, password);

    setAccessToken(session.access_token);

    return session;
  }, []);

  const loginWithToken = useCallback((accessToken: string) => {
    setAccessToken(accessToken);
  }, []);

  const logout = useCallback(() => {
    clearAccessToken();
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
      isAuthenticated: Boolean(accessToken),
      permissions,
      ...identity,
      login,
      loginWithToken,
      logout,
    }),
    [accessToken, permissions, identity, login, loginWithToken, logout],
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
