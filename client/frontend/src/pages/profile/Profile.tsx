import { useState, type FormEvent } from 'react';
import { useSearchParams } from 'react-router-dom';
import { PageHeader } from '../../components/layout/PageHeader';
import { Card } from '../../components/ui/Card';
import { Input } from '../../components/ui/Input';
import { Button } from '../../components/ui/Button';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { Tabs } from '../../components/ui/Tabs';
import { useAsyncData } from '../../hooks/useAsyncData';
import { getErrorMessage } from '../../services/api';
import { profileService, type Profile } from '../../services/profile';

type TabId = 'geral' | 'plano';

function GeneralForm({ initial }: { initial: Profile }) {
  const [email, setEmail] = useState(initial.email);
  const [note, setNote] = useState(initial.note);
  const [password, setPassword] = useState('');
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState('');
  const [saved, setSaved] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setFormError('');
    setSaved(false);
    try {
      const payload: { email: string; note: string; password?: string } = {
        email: email.trim(),
        note,
      };
      if (password.trim()) payload.password = password;
      await profileService.update(payload);
      setPassword('');
      setSaved(true);
    } catch (err) {
      setFormError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card title="Dados pessoais">
      <form className="max-w-lg space-y-4" onSubmit={submit}>
        {formError && <Alert variant="error">{formError}</Alert>}
        {saved && <Alert variant="success">Dados atualizados.</Alert>}
        <Input
          id="profile-email"
          label="E-mail"
          type="email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
        <Input
          id="profile-note"
          label="Apelido / descrição"
          value={note}
          onChange={(event) => setNote(event.target.value)}
        />
        <Input
          id="profile-password"
          label="Nova senha (deixe em branco para manter)"
          type="password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        <Button type="submit" loading={saving}>
          Salvar
        </Button>
      </form>
    </Card>
  );
}

function GeneralTab() {
  const { data, error, loading, reload } = useAsyncData(profileService.get, []);

  if (loading) {
    return (
      <div className="flex justify-center py-10">
        <Spinner size="lg" />
      </div>
    );
  }

  if (error) {
    return (
      <Alert variant="error" onRetry={reload}>
        {error}
      </Alert>
    );
  }

  if (!data) return null;

  return <GeneralForm key={data.updated_at} initial={data} />;
}

function PlanTab() {
  return (
    <Card title="Plano">
      <p className="text-sm text-slate-600">
        O gerenciamento de planos e cobrança ainda não está disponível.
      </p>
      <p className="mt-2 text-sm text-muted">Plano atual: —</p>
    </Card>
  );
}

export default function Profile() {
  const [params, setParams] = useSearchParams();
  const tab: TabId = params.get('tab') === 'plano' ? 'plano' : 'geral';

  return (
    <div className="space-y-6">
      <PageHeader
        title="Minha conta"
        description="Gerencie seus dados pessoais e consulte o seu plano."
      />
      <Tabs
        active={tab}
        onChange={(id) =>
          setParams(id === 'plano' ? { tab: 'plano' } : {}, { replace: true })
        }
        tabs={[
          { id: 'geral', label: 'Geral', content: <GeneralTab /> },
          { id: 'plano', label: 'Plano', content: <PlanTab /> },
        ]}
      />
    </div>
  );
}
