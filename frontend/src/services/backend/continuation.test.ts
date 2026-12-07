import { describe, expect, it } from 'vitest';

import type { BaseRef } from '../../api/client';
import type { Artifact, Session } from '../../types';
import {
  continuationBaseOptions,
  defaultContinuationBase,
  resolveContinuationBase,
} from './continuation';

function artifact(id: string, state: Artifact['state'] = 'published'): Artifact {
  return {
    artifact_id: id,
    job_id: 'job-1',
    label: `${id}.xlsx`,
    format: 'xlsx',
    size_bytes: 1024,
    kind: 'result',
    state,
    sha256: `sha-${id}`,
  };
}

function session(artifacts: Artifact[], fileIds: string[] = []): Session {
  return {
    id: 'task-1',
    title: '订单处理',
    status: 'succeeded',
    created_at: '2026-12-06T00:00:00Z',
    updated_at: '2026-12-06T00:01:00Z',
    messages: [
      {
        id: 'user-1',
        role: 'user',
        content: '第一轮',
        created_at: '2026-12-06T00:00:00Z',
      },
    ],
    uploads: fileIds.map((fileId) => ({
      upload_id: `upload-${fileId}`,
      file_id: fileId,
      original_name: 'orders.csv',
      format: 'csv',
      size_bytes: 2048,
      status: 'validated',
    })),
    artifacts,
    jobs: [],
  };
}

describe('continuation baseline', () => {
  it('defaults to the latest published deliverable', () => {
    const current = session([
      artifact('staged', 'staged'),
      artifact('old'),
      artifact('latest'),
    ]);

    expect(defaultContinuationBase(current)).toEqual({
      kind: 'artifact',
      id: 'latest',
    });
  });

  it('falls back to the original upload when no artifact is deliverable', () => {
    const current = session([artifact('staged', 'staged')], ['file-1']);

    expect(defaultContinuationBase(current)).toEqual({
      kind: 'uploaded_file',
      id: 'file-1',
    });
  });

  it('keeps an explicit selection and rejects stale refs', () => {
    const current = session([artifact('latest')], ['file-1']);
    const requested: BaseRef = { kind: 'uploaded_file', id: 'file-1' };
    const stale: BaseRef = { kind: 'artifact', id: 'missing' };

    expect(resolveContinuationBase(current, requested)).toEqual(requested);
    expect(resolveContinuationBase(current, stale)).toEqual({
      kind: 'artifact',
      id: 'latest',
    });
  });

  it('lists published artifacts before original uploads', () => {
    const options = continuationBaseOptions(
      session([artifact('latest'), artifact('staged', 'staged')], ['file-1']),
    );

    expect(options.map((item) => item.ref)).toEqual([
      { kind: 'artifact', id: 'latest' },
      { kind: 'uploaded_file', id: 'file-1' },
    ]);
    expect(options[0].label).toBe('latest.xlsx');
    expect(options[1].label).toBe('orders.csv');
    expect(options[0].format).toBe('xlsx');
    expect(options[1].format).toBe('csv');
  });
});
