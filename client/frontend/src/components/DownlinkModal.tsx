import { useState } from 'react';
import { getErrorMessage } from '../services/api';
import { downlinkService } from '../services/downlink';
import { Alert } from './ui/Alert';
import { Button } from './ui/Button';
import { Modal } from './ui/Modal';

interface DownlinkModalProps {
  open: boolean;
  devEui: string | null;
  onClose: () => void;
}

export function DownlinkModal({ open, devEui, onClose }: DownlinkModalProps) {
  const [payloadJson, setPayloadJson] = useState('{\n  "cmd": "on"\n}');
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [loading, setLoading] = useState(false);

  function handleClose() {
    setPayloadJson('{\n  "cmd": "on"\n}');
    setError('');
    setSuccess('');
    setLoading(false);
    onClose();
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!devEui) return;

    setError('');
    setSuccess('');

    // Validação explícita de JSON antes de enviar.
    try {
      JSON.parse(payloadJson);
    } catch {
      setError('JSON inválido. Verifique a sintaxe do payload.');
      return;
    }

    setLoading(true);
    try {
      await downlinkService.send({
        dev_eui: devEui,
        payload_json: payloadJson,
      });
      setSuccess('Comando enfileirado com sucesso.');
    } catch (err) {
      setError(getErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <Modal
      open={open}
      onClose={handleClose}
      title="Enviar Comando"
      footer={
        <>
          <Button variant="secondary" onClick={handleClose} disabled={loading}>
            Cancelar
          </Button>
          <Button
            type="submit"
            form="downlink-form"
            loading={loading}
            disabled={!devEui}
          >
            Enviar
          </Button>
        </>
      }
    >
      <form id="downlink-form" className="space-y-4" onSubmit={handleSubmit}>
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-muted">
            DevEUI
          </p>
          <p className="mt-1 font-mono text-sm text-slate-700">
            {devEui ?? '—'}
          </p>
        </div>

        {error && <Alert variant="error">{error}</Alert>}
        {success && <Alert variant="success">{success}</Alert>}

        <div className="space-y-1.5">
          <label
            htmlFor="downlink-payload"
            className="block text-sm font-medium text-slate-700"
          >
            Payload (JSON)
          </label>
          <textarea
            id="downlink-payload"
            value={payloadJson}
            onChange={(e) => setPayloadJson(e.target.value)}
            rows={8}
            spellCheck={false}
            className="block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-sm text-slate-900 shadow-sm outline-none transition placeholder:text-slate-400 focus:border-primary-500 focus:ring-2 focus:ring-primary-500/20"
            placeholder='{"cmd":"on"}'
          />
          <p className="text-xs text-slate-500">
            Informe um JSON válido. Ele será enviado como downlink para o
            dispositivo.
          </p>
        </div>
      </form>
    </Modal>
  );
}
