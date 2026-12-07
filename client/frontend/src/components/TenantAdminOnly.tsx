import type { ReactNode } from 'react';
import { Navigate, useParams } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';

// oxlint-disable-next-line react/only-export-components -- hook exposto junto do guard
export function useIsTenantAdmin(tenantId: string): boolean {
  const { permissions } = useAuth();
  return (
    permissions.includes('user:read') ||
    permissions.includes(`tenant:${tenantId}:admin`)
  );
}

/** Protege rotas de gestão de membros ao admin do tenant (ou admin global). */
export function TenantAdminOnly({ children }: { children: ReactNode }) {
  const { tenantId = '' } = useParams();
  const allowed = useIsTenantAdmin(tenantId);

  if (!allowed) {
    return <Navigate to={`/tenants/${tenantId}`} replace />;
  }

  return <>{children}</>;
}
