import { lazy, Suspense } from 'react';
import { Navigate, Routes, Route } from 'react-router-dom';
import { Spinner } from './components/ui/Spinner';
import { AppShell } from './components/layout/AppShell';
import { AuthGuard } from './components/AuthGuard';
import { TenantAdminOnly } from './components/TenantAdminOnly';

const TenantListPage = lazy(() => import('./pages/tenants/TenantListPage'));
const TenantDetailPage = lazy(() => import('./pages/tenants/TenantDetailPage'));
const ApplicationDetailPage = lazy(
  () => import('./pages/applications/ApplicationDetailPage'),
);
const DeviceListPage = lazy(() => import('./pages/devices/DeviceListPage'));
const Users = lazy(() => import('./pages/users/Users'));
const Rules = lazy(() => import('./pages/rules/Rules'));
const Alerts = lazy(() => import('./pages/alerts/Alerts'));
const History = lazy(() => import('./pages/history/History'));
const SystemStatus = lazy(() => import('./pages/status/SystemStatus'));
const OnboardingWizard = lazy(
  () => import('./pages/onboarding/OnboardingWizard'),
);
const DashboardSelectPage = lazy(
  () => import('./pages/dashboard/DashboardSelectPage'),
);
const Dashboard = lazy(() => import('./pages/dashboard/Dashboard'));
const Login = lazy(() => import('./pages/Login'));
const AuthCallback = lazy(() => import('./pages/AuthCallback'));
const NotFound = lazy(() => import('./pages/NotFound'));
const Profile = lazy(() => import('./pages/profile/Profile'));

export function AppRoutes() {
  return (
    <Suspense
      fallback={
        <div className="flex h-screen items-center justify-center">
          <Spinner size="lg" />
        </div>
      }
    >
      <Routes>
        <Route path="/" element={<Navigate to="/tenants" replace />} />
        <Route path="/login" element={<Login />} />
        <Route path="/auth/callback" element={<AuthCallback />} />

        <Route
          element={
            <AuthGuard>
              <AppShell />
            </AuthGuard>
          }
        >
          <Route path="/tenants" element={<TenantListPage />} />
          {/*
            Alias aceito como destino pós-login (/orgs) por compatibilidade com o
            critério de aceite; a rota canônica de organizações/tenants é /tenants.
          */}
          <Route path="/orgs" element={<Navigate to="/tenants" replace />} />
          <Route path="/tenants/:tenantId" element={<TenantDetailPage />} />
          <Route
            path="/tenants/:tenantId/users"
            element={
              <TenantAdminOnly>
                <Users />
              </TenantAdminOnly>
            }
          />
          <Route
            path="/tenants/:tenantId/applications/:appId"
            element={<ApplicationDetailPage />}
          />
          <Route path="/devices" element={<DeviceListPage />} />
          <Route path="/rules" element={<Rules />} />
          <Route path="/alerts" element={<Alerts />} />
          <Route path="/dashboard" element={<DashboardSelectPage />} />
          <Route path="/dashboard/:appId" element={<Dashboard />} />
          <Route path="/history" element={<History />} />
          <Route path="/status" element={<SystemStatus />} />
          <Route path="/onboarding" element={<OnboardingWizard />} />
          <Route path="/profile" element={<Profile />} />
          <Route path="*" element={<NotFound />} />
        </Route>
      </Routes>
    </Suspense>
  );
}
