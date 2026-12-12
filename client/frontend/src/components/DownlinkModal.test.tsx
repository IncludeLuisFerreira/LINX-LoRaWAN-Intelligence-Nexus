import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ComponentProps } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DownlinkModal } from './DownlinkModal';

const sendMock = vi.hoisted(() => vi.fn());

vi.mock('../services/downlink', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/downlink')>();
  return {
    ...actual,
    downlinkService: { send: sendMock },
  };
});

const DEV_EUI = '0011223344556677';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function renderModal(
  props: Partial<ComponentProps<typeof DownlinkModal>> = {},
) {
  const onClose = vi.fn();
  const utils = render(
    <DownlinkModal open devEui={DEV_EUI} onClose={onClose} {...props} />,
  );
  return { ...utils, onClose };
}

function payloadField(): HTMLTextAreaElement {
  return screen.getByLabelText('Payload (JSON)') as HTMLTextAreaElement;
}

describe('DownlinkModal', () => {
  beforeEach(() => {
    sendMock.mockReset();
    sendMock.mockResolvedValue({ status: 'queued' });
  });

  it('mostra o DevEUI e o payload inicial', () => {
    renderModal();

    expect(screen.getByRole('dialog', { name: 'Enviar Comando' })).toBeTruthy();
    expect(screen.getByText(DEV_EUI)).toBeTruthy();
    expect(payloadField().value).toContain('"cmd": "on"');
  });

  it('bloqueia JSON inválido antes de chamar o serviço', async () => {
    const user = userEvent.setup();
    renderModal();

    fireEvent.change(payloadField(), { target: { value: '{' } });
    await user.click(screen.getByRole('button', { name: 'Enviar' }));

    expect(await screen.findByText('JSON inválido.')).toBeTruthy();
    expect(sendMock).not.toHaveBeenCalled();
    expect(payloadField()).toHaveAttribute('aria-invalid', 'true');
    expect(payloadField().getAttribute('aria-describedby')).toContain(
      'downlink-payload-error',
    );
  });

  it('recusa payload que não é objeto JSON', async () => {
    const user = userEvent.setup();
    renderModal();

    fireEvent.change(payloadField(), { target: { value: '[1,2]' } });
    await user.click(screen.getByRole('button', { name: 'Enviar' }));

    expect(
      await screen.findByText('O payload deve ser um objeto JSON.'),
    ).toBeTruthy();
    expect(sendMock).not.toHaveBeenCalled();
  });

  it('bloqueia payload acima de 242 bytes e mostra o contador', async () => {
    renderModal();

    fireEvent.change(payloadField(), {
      target: { value: JSON.stringify({ data: 'a'.repeat(300) }) },
    });

    expect(screen.getByRole('button', { name: 'Enviar' })).toBeDisabled();
    await waitFor(() => {
      expect(screen.getByText(/\d+\/242 bytes/)).toBeTruthy();
    });
    expect(sendMock).not.toHaveBeenCalled();
  });

  it('envia f_port e confirmed configurados', async () => {
    const user = userEvent.setup();
    renderModal();

    fireEvent.change(payloadField(), { target: { value: '{"cmd":"off"}' } });
    fireEvent.change(screen.getByLabelText('FPort'), {
      target: { value: '10' },
    });
    await user.click(screen.getByLabelText('Downlink confirmado'));
    await user.click(screen.getByRole('button', { name: 'Enviar' }));

    await waitFor(() => expect(sendMock).toHaveBeenCalledTimes(1));
    expect(sendMock).toHaveBeenCalledWith({
      dev_eui: DEV_EUI,
      payload_json: '{"cmd":"off"}',
      f_port: 10,
      confirmed: true,
      signal: expect.any(AbortSignal),
    });
  });

  it('rejeita FPort fora de 1..223 sem chamar o serviço', async () => {
    const user = userEvent.setup();
    renderModal();

    fireEvent.change(screen.getByLabelText('FPort'), {
      target: { value: '224' },
    });
    await user.click(screen.getByRole('button', { name: 'Enviar' }));

    expect(
      await screen.findByText('Informe um inteiro entre 1 e 223.'),
    ).toBeTruthy();
    expect(sendMock).not.toHaveBeenCalled();
  });

  it('mostra sucesso e impede reenvio acidental do mesmo payload', async () => {
    const user = userEvent.setup();
    const { onClose } = renderModal();

    await user.click(screen.getByRole('button', { name: 'Enviar' }));

    expect(
      await screen.findByText('Comando enfileirado com sucesso.'),
    ).toBeTruthy();
    expect(sendMock).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: 'Enviar' })).toBeNull();
    expect(payloadField()).toBeDisabled();

    await user.click(screen.getByRole('button', { name: 'Fechar' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('mostra erro da API e permite tentar de novo', async () => {
    const user = userEvent.setup();
    sendMock.mockRejectedValueOnce(new Error('Falha no enqueue'));
    renderModal();

    await user.click(screen.getByRole('button', { name: 'Enviar' }));

    expect(await screen.findByText('Falha no enqueue')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Enviar' })).toBeEnabled();
  });

  it('começa do zero ao reabrir para outro device', async () => {
    const user = userEvent.setup();
    const { unmount } = renderModal();

    await user.click(screen.getByRole('button', { name: 'Enviar' }));
    expect(
      await screen.findByText('Comando enfileirado com sucesso.'),
    ).toBeTruthy();

    unmount();
    renderModal({ devEui: '8899aabbccddeeff' });

    expect(screen.queryByText('Comando enfileirado com sucesso.')).toBeNull();
    expect(screen.getByText('8899aabbccddeeff')).toBeTruthy();
    expect(payloadField().value).toContain('"cmd": "on"');
    expect(screen.getByRole('button', { name: 'Enviar' })).toBeEnabled();
  });

  it('ignora a resposta de um envio cancelado antes de resolver', async () => {
    const user = userEvent.setup();
    const pending = deferred<{ status: 'queued' }>();
    sendMock.mockReturnValueOnce(pending.promise);
    const { onClose } = renderModal();

    await user.click(screen.getByRole('button', { name: 'Enviar' }));
    await user.click(screen.getByRole('button', { name: 'Cancelar' }));
    expect(onClose).toHaveBeenCalledTimes(1);

    await act(async () => {
      pending.resolve({ status: 'queued' });
      await pending.promise;
    });

    expect(screen.queryByText('Comando enfileirado com sucesso.')).toBeNull();
  });

  it('fecha com Escape e restaura o foco', async () => {
    const user = userEvent.setup();
    const trigger = document.createElement('button');
    trigger.textContent = 'Abrir';
    document.body.appendChild(trigger);
    trigger.focus();

    const { onClose, rerender } = renderModal();

    expect(payloadField()).toHaveFocus();

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);

    // O pai fecharia o modal; a restauração de foco acontece na limpeza.
    rerender(<DownlinkModal open={false} devEui={DEV_EUI} onClose={onClose} />);
    expect(trigger).toHaveFocus();

    trigger.remove();
  });
});
