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

function namingDetail(): TaskDetailDto {
  const base = detail();
  return {
    ...base,
    uploaded_files: [
      {
        file_id: 'upload-file-1',
        upload_id: 'upload-1',
        original_name: '上下文工程.docx',
        format: 'docx',
        size_bytes: 10,
        sha256: 'u',
        selected_role: null,
        candidate_roles: [],
      },
    ],
    jobs: [
      {
        job_id: 'job-edit',
        job_type: 'edit',
        goal: '删除正文第二行',
        status: 'succeeded',
        depends_on: [],
        input_refs: [
          { kind: 'upload', id: 'upload-file-1', role: 'source_file' },
        ],
        result_artifact_ids: ['artifact-edit'],
        warnings: [],
      },
      {
        job_id: 'job-pdf',
        job_type: 'convert',
        goal: '转换为 PDF',
        status: 'succeeded',
        depends_on: ['job-edit'],
        input_refs: [
          { kind: 'artifact', id: 'artifact-edit', role: 'conversion_input' },
        ],
        result_artifact_ids: ['artifact-pdf'],
        warnings: [],
      },
    ] as unknown as TaskDetailDto['jobs'],
    artifacts: [
      {
        artifact_id: 'artifact-edit',
        job_id: 'job-edit',
        kind: 'result',
        format: 'docx',
        sha256: 'e',
        size_bytes: 10,
        state: 'published',
        published_at: '2026-12-06T00:00:10Z',
      },
      {
        artifact_id: 'artifact-pdf',
        job_id: 'job-pdf',
        kind: 'result',
        format: 'pdf',
        sha256: 'p',
        size_bytes: 10,
        state: 'published',
        published_at: '2026-12-06T00:00:20Z',
      },
    ],
    result_groups: [],
  };
}

describe('artifact naming', () => {
  it('names every artifact distinctly and follows multi-turn sources', () => {
    const session = toSession(namingDetail());
    const labels = session.artifacts.map((item) => item.label);
    expect(labels).toEqual(['上下文工程（编辑副本）.docx', '上下文工程（编辑副本）.pdf']);
    expect(new Set(labels).size).toBe(labels.length);
  });

  it('suffixes duplicate names instead of collapsing them', () => {
    const input = namingDetail();
    const duplicated: TaskDetailDto = {
      ...input,
      artifacts: [
        ...input.artifacts,
        {
          artifact_id: 'artifact-pdf-2',
          job_id: 'job-pdf',
          kind: 'result',
          format: 'pdf',
          sha256: 'q',
          size_bytes: 10,
          state: 'published',
          published_at: '2026-12-06T00:00:30Z',
        },
      ],
    };
    const labels = toSession(duplicated).artifacts.map((item) => item.label);
    expect(labels[2]).toBe('上下文工程（编辑副本）(2).pdf');
  });
});
