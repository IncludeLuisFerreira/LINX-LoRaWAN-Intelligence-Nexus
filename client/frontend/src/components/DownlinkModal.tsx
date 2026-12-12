import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from 'react';
import { getErrorMessage } from '../services/api';
import {
  MAX_DOWNLINK_BYTES,
  MAX_F_PORT,
  MIN_F_PORT,
  downlinkPayloadBytes,
  downlinkService,
  validateDownlinkPayload,
} from '../services/downlink';
import { Alert } from './ui/Alert';
import { Button } from './ui/Button';
import { Input } from './ui/Input';
import { Modal } from './ui/Modal';

const DEFAULT_PAYLOAD = '{\n  "cmd": "on"\n}';

interface DownlinkModalProps {
  open: boolean;
  devEui: string | null;
  onClose: () => void;
}

interface InFlightRequest {
  id: number;
  controller: AbortController;
}

export function DownlinkModal({ open, devEui, onClose }: DownlinkModalProps) {
  const [payloadJson, setPayloadJson] = useState(DEFAULT_PAYLOAD);
  const [fPort, setFPort] = useState(String(MIN_F_PORT));
  const [confirmed, setConfirmed] = useState(false);
  const [fieldError, setFieldError] = useState('');
  const [fPortError, setFPortError] = useState('');
  const [requestError, setRequestError] = useState('');
  const [success, setSuccess] = useState('');
  const [loading, setLoading] = useState(false);
  const [sent, setSent] = useState(false);

  const requestRef = useRef<InFlightRequest | null>(null);
  const requestIdRef = useRef(0);

  const abortRequest = useCallback(() => {
    requestRef.current?.controller.abort();
    requestRef.current = null;
  }, []);

  const resetState = useCallback(() => {
    setPayloadJson(DEFAULT_PAYLOAD);
    setFPort(String(MIN_F_PORT));
    setConfirmed(false);
    setFieldError('');
    setFPortError('');
    setRequestError('');
    setSuccess('');
    setLoading(false);
    setSent(false);
  }, []);

  // Ao fechar, aborta o POST em voo; a resposta atrasada é ignorada abaixo.
  useEffect(() => {
    if (!open) abortRequest();
  }, [open, abortRequest]);

  useEffect(() => () => abortRequest(), [abortRequest]);

  function handleClose() {
    abortRequest();
    resetState();
    onClose();
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!devEui || loading || sent) return;

    setFieldError('');
    setFPortError('');
    setRequestError('');
    setSuccess('');

    const parsedPort = Number(fPort);
    const validPort =
      Number.isInteger(parsedPort) &&
      parsedPort >= MIN_F_PORT &&
      parsedPort <= MAX_F_PORT;
    if (!validPort) {
      setFPortError(`Informe um inteiro entre ${MIN_F_PORT} e ${MAX_F_PORT}.`);
    }

    let payloadValid = true;
    try {
      validateDownlinkPayload(payloadJson);
    } catch (err) {
      payloadValid = false;
      setFieldError(err instanceof Error ? err.message : 'Payload inválido.');
    }

    if (!validPort || !payloadValid) return;

    abortRequest();
    const controller = new AbortController();
    const id = ++requestIdRef.current;
    requestRef.current = { id, controller };

    setLoading(true);
    try {
      await downlinkService.send({
        dev_eui: devEui,
        payload_json: payloadJson,
        f_port: parsedPort,
        confirmed,
        signal: controller.signal,
      });
      if (requestRef.current?.id !== id) return;
      setSuccess('Comando enfileirado com sucesso.');
      setSent(true);
    } catch (err) {
      if (requestRef.current?.id !== id || controller.signal.aborted) return;
      setRequestError(getErrorMessage(err));
    } finally {
      if (requestRef.current?.id === id) {
        requestRef.current = null;
        setLoading(false);
      }
    }
  }

  const payloadBytes = downlinkPayloadBytes(payloadJson);
  const overLimit = payloadBytes > MAX_DOWNLINK_BYTES;
  const payloadInvalid = Boolean(fieldError) || overLimit;
  const describedBy = [
    'downlink-payload-help',
    fieldError ? 'downlink-payload-error' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <Modal
      open={open}
      onClose={handleClose}
      title="Enviar Comando"
      footer={
        sent ? (
          <Button variant="secondary" onClick={handleClose}>
            Fechar
          </Button>
        ) : (
          <>
            <Button variant="secondary" onClick={handleClose}>
              Cancelar
            </Button>
            <Button
              type="submit"
              form="downlink-form"
              loading={loading}
              disabled={!devEui || overLimit}
            >
              Enviar
            </Button>
          </>
        )
      }
    >
      <form
        id="downlink-form"
        noValidate
        className="space-y-4"
        onSubmit={handleSubmit}
      >
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-muted">
            DevEUI
          </p>
          <p className="mt-1 font-mono text-sm text-slate-700">
            {devEui ?? '—'}
          </p>
        </div>

        {requestError && <Alert variant="error">{requestError}</Alert>}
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
            disabled={loading || sent}
            aria-invalid={payloadInvalid}
            aria-describedby={describedBy}
            className="block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 font-mono text-sm text-slate-900 shadow-sm outline-none transition placeholder:text-slate-400 focus:border-primary-500 focus:ring-2 focus:ring-primary-500/20 disabled:bg-slate-50"
            placeholder='{"cmd":"on"}'
          />
          <div className="flex items-center justify-between gap-2">
            <p id="downlink-payload-help" className="text-xs text-slate-500">
              Objeto JSON com até {MAX_DOWNLINK_BYTES} bytes; o backend envia em
              FPort configurado abaixo.
            </p>
            <p
              className={
                overLimit
                  ? 'shrink-0 text-xs font-semibold text-red-600'
                  : 'shrink-0 text-xs text-slate-500'
              }
            >
              {payloadBytes}/{MAX_DOWNLINK_BYTES} bytes
            </p>
          </div>
          {fieldError && (
            <p
              id="downlink-payload-error"
              className="text-xs font-medium text-red-600"
            >
              {fieldError}
            </p>
          )}
        </div>

        <fieldset className="grid grid-cols-[8rem_1fr] items-end gap-3">
          <Input
            label="FPort"
            id="downlink-f-port"
            name="f_port"
            type="number"
            min={MIN_F_PORT}
            max={MAX_F_PORT}
            step={1}
            value={fPort}
            onChange={(e) => setFPort(e.target.value)}
            disabled={loading || sent}
            error={fPortError}
          />
          <label className="flex items-center gap-2 pb-2 text-sm text-slate-700">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
              disabled={loading || sent}
              className="h-4 w-4 rounded border-slate-300 text-primary-600 focus:ring-primary-500"
            />
            Downlink confirmado
          </label>
        </fieldset>
      </form>
    </Modal>
  );
}
