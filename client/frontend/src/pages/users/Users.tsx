import { useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  inviteLink,
  userService,
  type InviteOutput,
  type TenantMemberOutput,
  type UserRole,
} from '../../services/user';
import { useAsyncData } from '../../hooks/useAsyncData';
import { getErrorMessage } from '../../services/api';
import { useAuth } from '../../contexts/AuthContext';
import { PageHeader } from '../../components/layout/PageHeader';
import { Breadcrumbs } from '../../components/ui/Breadcrumbs';
import { Table, type Column } from '../../components/ui/Table';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { Modal } from '../../components/ui/Modal';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { Plus } from '../../components/ui/icons';

const ROLE_OPTIONS: { value: UserRole; label: string }[] = [
  { value: 'member', label: 'Membro' },
  { value: 'admin', label: 'Administrador' },
];

export default function Users() {
  const { tenantId = '' } = useParams();
  const { userId } = useAuth();
  const { data, error, loading, reload } = useAsyncData(
    () => userService.listMembers(tenantId),
    [tenantId],
  );

  const [inviting, setInviting] = useState(false);
  const [inviteEmail, setInviteEmail] = useState('');
  const [inviteRole, setInviteRole] = useState<UserRole>('member');
  const [inviteResult, setInviteResult] = useState<InviteOutput | null>(null);
  const [editingRole, setEditingRole] =
    useState<TenantMemberOutput | null>(null);
  const [editRole, setEditRole] = useState<UserRole>('member');
  const [removing, setRemoving] = useState<TenantMemberOutput | null>(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState('');
  const [removeError, setRemoveError] = useState('');

  const members = data ?? [];
  const activeAdmins = members.filter(
    (member) => member.is_admin && member.is_active,
  ).length;

  function openInvite() {
    setInviteEmail('');
    setInviteRole('member');
    setInviteResult(null);
    setFormError('');
    setInviting(true);
  }

  function openRoleModal(member: TenantMemberOutput) {
    setEditRole(member.is_admin ? 'admin' : 'member');
    setFormError('');
    setEditingRole(member);
  }

  async function handleInvite() {
    setFormError('');
    if (!tenantId) {
      setFormError('Tenant inválido para o convite.');
      return;
    }
    setBusy(true);
    try {
      setInviteResult(
        await userService.invite(tenantId, {
          email: inviteEmail.trim(),
          role: inviteRole,
        }),
      );
    } catch (err) {
      setFormError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleRoleChange() {
    if (!editingRole) return;
    setFormError('');
    if (editingRole.user_id === userId && editRole !== 'admin') {
      setFormError('Você não pode rebaixar a própria conta.');
      return;
    }
    if (editingRole.is_admin && editRole !== 'admin' && activeAdmins <= 1) {
      setFormError('Não é possível rebaixar o último administrador do tenant.');
      return;
    }
    setBusy(true);
    try {
      await userService.upsertMember(tenantId, {
        user_id: editingRole.user_id,
        is_admin: editRole === 'admin',
        is_device_admin: editingRole.is_device_admin,
        is_gateway_admin: editingRole.is_gateway_admin,
      });
      setEditingRole(null);
      reload();
    } catch (err) {
      setFormError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function openRemove(member: TenantMemberOutput) {
    setRemoveError('');
    setRemoving(member);
  }

  async function handleRemove() {
    if (!removing) return;
    setRemoveError('');
    if (removing.user_id === userId) {
      setRemoveError('Você não pode remover a própria conta.');
      return;
    }
    if (removing.is_admin && activeAdmins <= 1) {
      setRemoveError(
        'Não é possível remover o último administrador do tenant.',
      );
      return;
    }
    setBusy(true);
    try {
      await userService.removeMember(tenantId, removing.user_id);
      setRemoving(null);
      reload();
    } catch (err) {
      setRemoveError(getErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const columns: Column<TenantMemberOutput>[] = [
    {
      key: 'email',
      header: 'E-mail',
      render: (member) => (
        <span className="font-medium text-slate-800">{member.email}</span>
      ),
    },
    {
      key: 'role',
      header: 'Papel',
      render: (member) => (
        <Badge color={member.is_admin ? 'blue' : 'gray'}>
          {member.is_admin ? 'Administrador' : 'Membro'}
        </Badge>
      ),
    },
    {
      key: 'status',
      header: 'Status',
      render: (member) => (
        <Badge color={member.is_active ? 'green' : 'red'}>
          {member.is_active ? 'Ativo' : 'Inativo'}
        </Badge>
      ),
    },
    {
      key: 'actions',
      header: 'Ações',
      render: (member) => (
        <div className="flex flex-wrap gap-2">
          <Button
            variant="secondary"
            className="px-3 py-1.5 text-xs"
            aria-label={`Alterar papel de ${member.email}`}
            onClick={() => openRoleModal(member)}
          >
            Alterar papel
          </Button>
          <Button
            variant="danger"
            className="px-3 py-1.5 text-xs"
            aria-label={`Remover ${member.email} do tenant`}
            disabled={member.user_id === userId}
            onClick={() => openRemove(member)}
          >
            Remover
          </Button>
        </div>
      ),
    },
  ];

  const link = inviteResult ? inviteLink(inviteResult) : '';
  const token = inviteResult?.invite_token ?? inviteResult?.token;

  return (
    <div>
      <PageHeader
        title="Usuários"
        description="Gerencie os membros e os papéis desta organização."
        breadcrumbs={
          <Breadcrumbs
            items={[
              { label: 'Tenants', to: '/tenants' },
              { label: 'Usuários' },
            ]}
          />
        }
        actions={
          <Button onClick={openInvite}>
            <Plus className="h-4 w-4" />
            Convidar usuário
          </Button>
        }
      />

      {loading && (
        <div className="flex justify-center py-16">
          <Spinner size="lg" />
        </div>
      )}

      {!loading && error && (
        <Alert variant="error" onRetry={reload}>
          {error}
        </Alert>
      )}

      {!loading && !error && members.length === 0 && (
        <EmptyState
          title="Nenhum membro encontrado"
          description="Convide um usuário para começar a gerenciar o acesso à organização."
          action={
            <Button onClick={openInvite}>
              <Plus className="h-4 w-4" />
              Convidar usuário
            </Button>
          }
        />
      )}

      {!loading && !error && members.length > 0 && (
        <Table
          columns={columns}
          rows={members}
          rowKey={(member) => member.user_id}
        />
      )}

      <Modal
        open={inviting}
        title="Convidar usuário"
        onClose={() => setInviting(false)}
        footer={
          inviteResult ? (
            <Button variant="secondary" onClick={() => setInviting(false)}>
              Fechar
            </Button>
          ) : (
            <>
              <Button
                variant="secondary"
                onClick={() => setInviting(false)}
                disabled={busy}
              >
                Cancelar
              </Button>
              <Button type="submit" form="invite-form" loading={busy}>
                Gerar convite
              </Button>
            </>
          )
        }
      >
        <form
          id="invite-form"
          onSubmit={(event) => {
            event.preventDefault();
            void handleInvite();
          }}
          className="space-y-4"
        >
          {formError && <Alert variant="error">{formError}</Alert>}
          <Input
            label="E-mail"
            name="email"
            type="email"
            required
            value={inviteEmail}
            onChange={(event) => setInviteEmail(event.target.value)}
          />
          <Select
            label="Papel"
            name="role"
            options={ROLE_OPTIONS}
            value={inviteRole}
            onChange={(event) => setInviteRole(event.target.value as UserRole)}
          />
          {inviteResult && (
            <div
              role="status"
              className="space-y-2 rounded-lg border border-green-200 bg-green-50 p-3 text-sm text-green-800"
            >
              <p className="font-semibold">Convite gerado com sucesso.</p>
              {link && (
                <a
                  href={link}
                  className="break-all underline underline-offset-2"
                >
                  {link}
                </a>
              )}
              {token && <p className="break-all text-xs">Token: {token}</p>}
            </div>
          )}
        </form>
      </Modal>

      <Modal
        open={editingRole !== null}
        title="Alterar papel"
        onClose={() => setEditingRole(null)}
        footer={
          <>
            <Button
              variant="secondary"
              onClick={() => setEditingRole(null)}
              disabled={busy}
            >
              Cancelar
            </Button>
            <Button type="submit" form="role-form" loading={busy}>
              Salvar
            </Button>
          </>
        }
      >
        <form
          id="role-form"
          onSubmit={(event) => {
            event.preventDefault();
            void handleRoleChange();
          }}
          className="space-y-4"
        >
          {formError && <Alert variant="error">{formError}</Alert>}
          <p className="text-sm text-muted">
            Usuário: <span className="font-medium">{editingRole?.email}</span>
          </p>
          <Select
            label="Novo papel"
            name="newRole"
            options={ROLE_OPTIONS}
            value={editRole}
            onChange={(event) => setEditRole(event.target.value as UserRole)}
          />
        </form>
      </Modal>

      <ConfirmDialog
        open={removing !== null}
        title="Remover usuário"
        message={`Remover "${removing?.email}" deste tenant? O usuário perderá o acesso à organização.`}
        confirmLabel="Remover"
        loading={busy}
        error={removeError}
        onConfirm={handleRemove}
        onCancel={() => {
          setRemoving(null);
          setRemoveError('');
        }}
      />
    </div>
  );
}
