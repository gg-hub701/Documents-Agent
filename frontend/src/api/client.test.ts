import { afterEach, describe, expect, it, vi } from 'vitest';

import { createTurn, uploadFile } from './client';

afterEach(() => {
  vi.unstubAllGlobals();
});

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('api client request bodies', () => {
  it('lets the browser set the multipart boundary for uploads', async () => {
    let request: RequestInit | undefined;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        request = init;
        return jsonResponse({
          upload_id: 'upload-1',
          original_name: 'notes.txt',
          format: 'txt',
          size_bytes: 4,
          sha256: 'hash',
          status: 'validated',
          preflight: { template_candidate: false, warnings: [] },
          expires_at: null,
        });
      }),
    );

    await uploadFile(new File(['text'], 'notes.txt', { type: 'text/plain' }));

    const headers = new Headers(request?.headers);
    expect(headers.get('Content-Type')).toBeNull();
  });

  it('sends base_refs when creating a follow-up turn', async () => {
    let request: RequestInit | undefined;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        request = init;
        return jsonResponse({ task_id: 'task-1' });
      }),
    );

    await createTurn(
      'task-1',
      '继续处理',
      [{ kind: 'uploaded_file', id: 'file-1' }],
    );

    expect(JSON.parse(String(request?.body))).toEqual({
      instruction: '继续处理',
      base_refs: [{ kind: 'uploaded_file', id: 'file-1' }],
    });
  });
});
