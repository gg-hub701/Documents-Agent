import { describe, expect, it, vi } from 'vitest';

import {
  SecuritySessionError,
  initializeSecuritySession,
} from './securitySession';

describe('initializeSecuritySession', () => {
  it('loads health with same-origin credentials', async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await initializeSecuritySession(fetcher);

    expect(fetcher).toHaveBeenCalledWith('/health', {
      credentials: 'same-origin',
      cache: 'no-store',
    });
  });

  it('throws a stable error when health is unavailable', async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: 'error' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await expect(initializeSecuritySession(fetcher)).rejects.toBeInstanceOf(
      SecuritySessionError,
    );
  });

  it('throws a stable error when health JSON is malformed', async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response('', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await expect(initializeSecuritySession(fetcher)).rejects.toBeInstanceOf(
      SecuritySessionError,
    );
  });

  it('throws a stable error when health payload is not an object', async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response('null', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await expect(initializeSecuritySession(fetcher)).rejects.toBeInstanceOf(
      SecuritySessionError,
    );
  });
});
