import { useEffect, useState } from 'react';
import { useForm, useWatch } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { z } from 'zod';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/ui/Button';
import { Input } from '../../components/ui/Input';
import { Select } from '../../components/ui/Select';
import { Card } from '../../components/ui/Card';
import { Alert } from '../../components/ui/Alert';
import { Spinner } from '../../components/ui/Spinner';
import { EmptyState } from '../../components/ui/EmptyState';
import { Modal } from '../../components/ui/Modal';
import { ConfirmDialog } from '../../components/ui/ConfirmDialog';
import { Table, type Column } from '../../components/ui/Table';
import { useAsyncData } from '../../hooks/useAsyncData';
import { getErrorMessage } from '../../services/api';
import { loadApplicationsByTenant } from '../../services/app';
import { deviceService } from '../../services/device';
import { telemetryService } from '../../services/telemetry';
import {
  notificationContactService,
  type NotificationContact,
} from '../../services/notificationContact';
import { tenantService } from '../../services/tenant';
import { ContactChipInput } from './ContactChipInput';
import {
  RULE_ACTION_TYPES,
  RULE_OPERATORS,
  ruleService,
  type Rule,
} from '../../services/rule';

const schema = z.object({
  application_id: z.string().min(1, 'Selecione uma aplicação'),
  sensor_field: z.string().trim().min(1, 'Informe o campo do sensor'),
  operator: z.enum(RULE_OPERATORS, { error: 'Selecione um operador' }),
  threshold: z.coerce.number({ error: 'Informe um número válido' }),
  action_type: z.enum(RULE_ACTION_TYPES, { error: 'Selecione uma ação' }),
  notification_contact_ids: z.array(z.string()).default([]),
});

// `z.coerce.number` aceita strings do input e devolve number; separar entrada
// e saída mantém o resolver e o submit corretamente tipados.
type RuleFormInput = z.input<typeof schema>;
type RuleForm = z.output<typeof schema>;

const operatorOptions = RULE_OPERATORS.map((value) => ({
  value,
  label: value,
}));

const actionOptions = [
  { value: 'downlink', label: 'Downlink' },
  { value: 'telegram', label: 'Telegram' },
  { value: 'email', label: 'E-mail' },
];

async function loadApplicationOptions(): Promise<
  { value: string; label: string }[]
> {
  const tenants = await tenantService.list();
  const appsByTenant = await loadApplicationsByTenant(tenants);
  return tenants.flatMap((tenant) =>
    (appsByTenant[tenant.id] ?? []).map((app) => ({
      value: app.id,
      label: `${tenant.name} / ${app.name}`,
    })),
  );
}

type FieldOption = { value: string; label: string };

/**
 * Campos disponíveis para regra em uma aplicação: une os `telemetry_fields`
 * configurados (label/unidade) com as chaves numéricas realmente presentes no
 * histórico recente dos devices. Cobre devices sem preset e chaves ad-hoc.
 */
async function loadSensorFieldOptions(appId: string): Promise<FieldOption[]> {
  const devices = await deviceService.listByApp(appId);
  const labels = new Map<string, string>();
  for (const device of devices) {
    for (const field of device.telemetry_fields ?? []) {
      if (labels.has(field.field_name)) continue;
      const unit = field.unit ? ` (${field.unit})` : '';
      labels.set(field.field_name, `${field.label ?? field.field_name}${unit}`);
    }
  }

  const histories = await Promise.allSettled(
    devices.map((device) =>
      telemetryService.history(device.dev_eui, { limit: 100 }),
    ),
  );
  for (const result of histories) {
    if (result.status !== 'fulfilled') continue;
    for (const item of result.value.items) {
      for (const [key, value] of Object.entries(item.payload ?? {})) {
        if (typeof value !== 'number' || !Number.isFinite(value)) continue;
        if (!labels.has(key)) labels.set(key, key);
      }
    }
  }

  return [...labels.entries()].map(([value, label]) => ({ value, label }));
}

const updateSchema = schema.omit({ application_id: true });
type RuleUpdateFormInput = z.input<typeof updateSchema>;
type RuleUpdateForm = z.output<typeof updateSchema>;

interface EditRuleModalProps {
  open: boolean;
  rule: Rule | null;
  onClose: () => void;
  onSaved: () => void;
}

function EditRuleModal({ open, rule, onClose, onSaved }: EditRuleModalProps) {
  const {
    register,
    handleSubmit,
    reset,
    setError,
    setValue,
    control,
    formState: { errors, isSubmitting },
  } = useForm<RuleUpdateFormInput, unknown, RuleUpdateForm>({
    resolver: zodResolver(updateSchema),
  });

  const { data: fieldOptionsData } = useAsyncData(
    () =>
      rule?.application_id
        ? loadSensorFieldOptions(rule.application_id)
        : Promise.resolve([] as FieldOption[]),
    [rule?.application_id],
  );
  const fieldOptions = fieldOptionsData ?? [];
  const { data: contactData } = useAsyncData(
    () =>
      rule?.application_id
        ? notificationContactService.list(rule.application_id)
        : Promise.resolve([] as NotificationContact[]),
    [rule?.application_id],
  );
  const selectedContactIds =
    useWatch({ control, name: 'notification_contact_ids' }) ?? [];
  const currentActionType = useWatch({ control, name: 'action_type' });
  const contactChannel =
    currentActionType === 'email' || currentActionType === 'telegram'
      ? currentActionType
      : null;
  const sensorFieldOptions =
    rule && !fieldOptions.some((option) => option.value === rule.sensor_field)
      ? [
          { value: rule.sensor_field, label: rule.sensor_field },
          ...fieldOptions,
        ]
      : fieldOptions;

  useEffect(() => {
    if (!rule) return;
    reset({
      sensor_field: rule.sensor_field,
      operator: rule.operator,
      threshold: rule.threshold,
      action_type: rule.action_type,
      notification_contact_ids: (rule.notification_contacts ?? []).map(
        (contact) => contact.id,
      ),
    });
  }, [rule, reset]);

  async function submit(values: RuleUpdateForm) {
    if (!rule) return;
    try {
      await ruleService.update(rule.id, values);
      onSaved();
      onClose();
    } catch (err) {
      setError('root', { message: getErrorMessage(err) });
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Editar regra"
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={isSubmitting}>
            Cancelar
          </Button>
          <Button type="submit" form="edit-rule-form" loading={isSubmitting}>
            Salvar
          </Button>
        </>
      }
    >
      <form
        id="edit-rule-form"
        className="space-y-4"
        onSubmit={handleSubmit(submit)}
      >
        {errors.root && <Alert variant="error">{errors.root.message}</Alert>}
        <Select
          id="edit-sensor-field"
          label="Campo do sensor"
          placeholder="Selecione um campo"
          options={sensorFieldOptions}
          error={errors.sensor_field?.message}
          {...register('sensor_field')}
        />
        <Select
          id="edit-operator"
          label="Operador"
          options={operatorOptions}
          error={errors.operator?.message}
          {...register('operator')}
        />
        <Input
          id="edit-threshold"
          label="Limite"
          type="number"
          step="any"
          error={errors.threshold?.message}
          {...register('threshold', { valueAsNumber: true })}
        />
        <Select
          id="edit-action"
          label="Ação"
          options={actionOptions}
          error={errors.action_type?.message}
          {...register('action_type')}
          onChange={(event) => {
            setValue(
              'action_type',
              event.target.value as 'downlink' | 'telegram' | 'email',
            );
            setValue('notification_contact_ids', []);
          }}
        />
        {contactChannel && (
          <ContactChipInput
            appId={rule?.application_id ?? ''}
            channel={contactChannel}
            contacts={contactData ?? []}
            value={selectedContactIds}
            onChange={(ids) => setValue('notification_contact_ids', ids)}
          />
        )}
      </form>
    </Modal>
  );
}

export default function Rules() {
  const {
    register,
    handleSubmit,
    reset,
    setError,
    setValue,
    control,
    formState: { errors, isSubmitting },
  } = useForm<RuleFormInput, unknown, RuleForm>({
    resolver: zodResolver(schema),
    defaultValues: {
      application_id: '',
      sensor_field: '',
      operator: '>',
      threshold: 0,
      action_type: 'downlink',
      notification_contact_ids: [],
    },
  });

  const { data, error, loading, reload } = useAsyncData(ruleService.list, []);
  const rules = data ?? [];

  const { data: applicationOptions } = useAsyncData(loadApplicationOptions, []);

  const selectedApplicationId = useWatch({
    control,
    name: 'application_id',
  });
  const { data: sensorFieldData, loading: fieldsLoading } = useAsyncData(
    () =>
      selectedApplicationId
        ? loadSensorFieldOptions(selectedApplicationId)
        : Promise.resolve([] as FieldOption[]),
    [selectedApplicationId],
  );
  const sensorFieldOptions = sensorFieldData ?? [];

  const selectedActionType = useWatch({ control, name: 'action_type' });
  const { data: contactData } = useAsyncData(
    () =>
      selectedApplicationId
        ? notificationContactService.list(selectedApplicationId)
        : Promise.resolve([] as NotificationContact[]),
    [selectedApplicationId],
  );
  const selectedContactIds =
    useWatch({ control, name: 'notification_contact_ids' }) ?? [];

  const [editing, setEditing] = useState<Rule | null>(null);
  const [deleting, setDeleting] = useState<Rule | null>(null);
  const [deletingBusy, setDeletingBusy] = useState(false);
  const [deleteError, setDeleteError] = useState('');

  const columns: Column<Rule>[] = [
    { key: 'sensor_field', header: 'Campo do sensor' },
    { key: 'operator', header: 'Operador' },
    { key: 'threshold', header: 'Limite' },
    { key: 'action_type', header: 'Ação' },
    {
      key: 'actions',
      header: 'Ações',
      className: 'text-right',
      render: (rule) => (
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setEditing(rule)}>
            Editar
          </Button>
          <Button
            variant="danger"
            onClick={() => {
              setDeleteError('');
              setDeleting(rule);
            }}
          >
            Excluir
          </Button>
        </div>
      ),
    },
  ];

  async function confirmDelete() {
    if (!deleting) return;
    setDeletingBusy(true);
    setDeleteError('');
    try {
      await ruleService.remove(deleting.id);
      setDeleting(null);
      reload();
    } catch (err) {
      setDeleteError(getErrorMessage(err));
    } finally {
      setDeletingBusy(false);
    }
  }

  async function submit(values: RuleForm) {
    try {
      await ruleService.create(values);
      reset();
      reload();
    } catch (err) {
      setError('root', { message: getErrorMessage(err) });
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Regras de Negócio"
        description="Cadastre regras de telemetria e seus acionamentos (UC07)."
      />

      {errors.root && (
        <Alert variant="error" className="mb-4">
          {errors.root.message}
        </Alert>
      )}

      <Card
        title="Nova regra"
        action={
          <Button
            type="submit"
            form="rule-form"
            loading={isSubmitting}
            className="px-3 py-1.5"
          >
            Criar regra
          </Button>
        }
      >
        <form
          id="rule-form"
          className="space-y-4"
          onSubmit={handleSubmit(submit)}
        >
          <Select
            label="Aplicação"
            placeholder="Selecione uma aplicação"
            options={applicationOptions ?? []}
            error={errors.application_id?.message}
            {...register('application_id')}
            onChange={(event) => {
              setValue('application_id', event.target.value);
              setValue('sensor_field', '');
            }}
          />
          <Select
            label="Campo do sensor"
            placeholder={
              !selectedApplicationId
                ? 'Selecione uma aplicação primeiro'
                : fieldsLoading
                  ? 'Carregando campos…'
                  : 'Selecione um campo'
            }
            options={sensorFieldOptions}
            error={errors.sensor_field?.message}
            disabled={!selectedApplicationId}
            {...register('sensor_field')}
          />
          <Select
            label="Operador"
            options={operatorOptions}
            error={errors.operator?.message}
            {...register('operator')}
          />
          <Input
            label="Limite"
            type="number"
            step="any"
            error={errors.threshold?.message}
            {...register('threshold', { valueAsNumber: true })}
          />
          <Select
            label="Ação"
            options={actionOptions}
            error={errors.action_type?.message}
            {...register('action_type')}
            onChange={(event) => {
              setValue(
                'action_type',
                event.target.value as 'downlink' | 'telegram' | 'email',
              );
              setValue('notification_contact_ids', []);
            }}
          />
          {(selectedActionType === 'email' ||
            selectedActionType === 'telegram') && (
            <ContactChipInput
              appId={selectedApplicationId}
              channel={selectedActionType}
              contacts={contactData ?? []}
              value={selectedContactIds}
              onChange={(ids) => setValue('notification_contact_ids', ids)}
            />
          )}
        </form>
      </Card>

      <Card title="Regras existentes">
        {loading && (
          <div className="flex justify-center py-8">
            <Spinner size="lg" />
          </div>
        )}

        {!loading && error && (
          <Alert variant="error" onRetry={reload}>
            {error}
          </Alert>
        )}

        {!loading && !error && rules.length === 0 && (
          <EmptyState
            title="Nenhuma regra cadastrada"
            description="Crie a primeira regra para disparar ações quando a telemetria violar o limite."
          />
        )}

        {!loading && !error && rules.length > 0 && (
          <Table columns={columns} rows={rules} rowKey={(rule) => rule.id} />
        )}
      </Card>

      <EditRuleModal
        open={editing !== null}
        rule={editing}
        onClose={() => setEditing(null)}
        onSaved={reload}
      />

      <ConfirmDialog
        open={deleting !== null}
        title="Excluir regra"
        message={`Excluir a regra "${deleting?.sensor_field ?? ''}"? Isso também apaga o histórico de alertas dela.`}
        confirmLabel="Excluir"
        loading={deletingBusy}
        error={deleteError}
        onConfirm={confirmDelete}
        onCancel={() => setDeleting(null)}
      />
    </div>
  );
}
