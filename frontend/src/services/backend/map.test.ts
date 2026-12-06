import { describe, expect, it } from 'vitest';

import { isDeliverableArtifact } from '../../lib/artifacts';
import type { TaskDetailDto } from '../../api/client';
import { isActiveStatus, toSession } from './map';

const TASK_ID = '4d7f0c4c-39ca-47da-8c49-f17d5a0f6618';

function detail(): TaskDetailDto {
  return {
    task_id: TASK_ID,
    title: '测试任务',
    status: 'succeeded',
    created_at: '2026-12-06T00:00:00Z',
    updated_at: '2026-12-06T00:01:00Z',
    current_turn_id: null,
    aggregate: {},
    turns: [],
    messages: [],
    jobs: [],
    uploaded_files: [],
    artifacts: [
      {
        artifact_id: 'artifact-result',
        job_id: null,
        kind: 'result',
        format: 'docx',
        sha256: 'a',
        size_bytes: 1,
        state: 'published',
        published_at: '2026-12-06T00:01:00Z',
      },
      {
        artifact_id: 'artifact-staged',
        job_id: null,
        kind: 'result',
        format: 'pdf',
        sha256: 'b',
        size_bytes: 1,
        state: 'staged',
        published_at: null,
      },
      {
        artifact_id: 'artifact-page',
        job_id: null,
        kind: 'page_image',
        format: 'png',
        sha256: 'c',
        size_bytes: 1,
        state: 'published',
        published_at: '2026-12-06T00:01:00Z',
      },
    ],
    result_groups: [],
    recent_events: [],
    pending_clarification: null,
    started_at: null,
    finished_at: '2026-12-06T00:01:00Z',
  };
}

describe('backend mapping', () => {
  it('preserves artifact state and kind and only delivers published user outputs', () => {
    const session = toSession(detail());

    expect(session.artifacts.map((artifact) => artifact.kind)).toEqual([
      'result',
      'result',
      'page_image',
    ]);
    expect(session.artifacts.map((artifact) => artifact.state)).toEqual([
      'published',
      'staged',
      'published',
    ]);
    expect(session.artifacts.filter(isDeliverableArtifact)).toHaveLength(1);
  });

  it('treats every backend execution status as active', () => {
    for (const status of [
      'queued',
      'running',
      'waiting_dependency',
      'validating',
      'repairing',
      'awaiting_clarification',
    ]) {
      expect(isActiveStatus(status)).toBe(true);
    }
    expect(isActiveStatus('succeeded')).toBe(false);
  });
});
