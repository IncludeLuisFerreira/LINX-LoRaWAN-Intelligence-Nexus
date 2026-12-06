import { describe, expect, it } from 'vitest';
import config from '../astro.config.mjs';

describe('astro.config', () => {
  it('publica o site como estático, sem adapter de servidor', () => {
    expect(config.output).toBe('static');
    expect(config.adapter).toBeUndefined();
  });

  it('mantém a proteção de origem (CSRF) habilitada', () => {
    expect(config.security?.checkOrigin).toBe(true);
  });

  it('encaminha /api para o identity_api em desenvolvimento', () => {
    expect(config.vite?.server?.proxy?.['/api']?.target).toBe(
      'http://localhost:8000',
    );
  });
});
