// @vitest-environment jsdom

import {
  cleanup,
  render,
  screen,
  within,
} from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import type {
  ExecutionEvent,
  Schemas,
} from '../../lib/api/types';
import { JobDagTimelineView as JobDagTimeline } from './JobDagTimeline';

type JobSummary = Schemas['JobSummary'];

const readJobId = '11111111-1111-4111-8111-111111111111';
const convertJobId = '22222222-2222-4222-8222-222222222222';
const artifactId = '33333333-3333-4333-8333-333333333333';

function job(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    job_id: readJobId,
    job_type: 'read',
    goal: '读取季度数据',
    status: 'succeeded',
    dependency_state: 'ready',
    depends_on: [],
    input_refs: [],
    target_format: null,
    result_artifact_id: null,
    result_group_id: null,
    result_artifact_ids: [],
    warnings: [],
    blocked_reason: null,
    ...overrides,
  };
}

function baseEvent(seq: number, timestamp: string) {
  return {
    seq,
    task_id: '44444444-4444-4444-8444-444444444444',
    turn_id: '55555555-5555-4555-8555-555555555555',
    timestamp,
  };
}

afterEach(cleanup);

describe('JobDagTimeline', () => {
  it('keeps a successor waiting until its predecessor publishes', () => {
    const predecessor = job({
      job_id: readJobId,
      job_type: 'generate_from_scratch',
      goal: '生成季度报告 DOCX',
      result_artifact_id: artifactId,
      target_format: 'docx',
    });
    const successor = job({
      job_id: convertJobId,
      job_type: 'convert',
      goal: '将报告转换为 PDF',
      status: 'converting',
      depends_on: [readJobId],
      target_format: 'pdf',
    });
    const jobs = [successor, predecessor];

    const { rerender } = render(
      <JobDagTimeline
        jobs={jobs}
        events={[]}
        publishedArtifactIds={[]}
      />,
    );

    const waitingSuccessor = screen.getByTestId(
      `job-${convertJobId}`,
    );
    expect(
      within(waitingSuccessor).getByLabelText('步骤状态：等待前驱'),
    ).toBeTruthy();
    expect(
      within(waitingSuccessor).queryByLabelText('步骤状态：正在转换'),
    ).toBeNull();
    expect(
      within(waitingSuccessor).getByText('前驱发布后才继续'),
    ).toBeTruthy();
    expect(
      within(waitingSuccessor).getByText('生成季度报告 DOCX'),
    ).toBeTruthy();

    const ordered = screen.getAllByTestId(/^job-/);
    expect(ordered[0]?.getAttribute('data-job-id')).toBe(readJobId);

    rerender(
      <JobDagTimeline
        jobs={jobs}
        events={[]}
        publishedArtifactIds={[artifactId]}
      />,
    );
    expect(
      within(screen.getByTestId(`job-${convertJobId}`)).getByLabelText(
        '步骤状态：正在转换',
      ),
    ).toBeTruthy();
  });

  it('does not release a delivery job without publication evidence', () => {
    const predecessor = job({
      job_id: readJobId,
      job_type: 'generate_from_scratch',
      goal: '生成报告',
      status: 'succeeded',
      result_artifact_id: null,
      result_artifact_ids: [],
      result_group_id: null,
    });
    render(
      <JobDagTimeline
        jobs={[
          job({
            job_id: convertJobId,
            job_type: 'convert',
            goal: '转换报告',
            status: 'converting',
            depends_on: [readJobId],
          }),
          predecessor,
        ]}
        events={[]}
      />,
    );

    expect(
      within(screen.getByTestId(`job-${convertJobId}`)).getByLabelText(
        '步骤状态：等待前驱',
      ),
    ).toBeTruthy();
  });

  it('preserves unknown and blocked dependency state conservatively', () => {
    const unknownId = '99999999-9999-4999-8999-999999999999';
    render(
      <JobDagTimeline
        jobs={[
          job({
            job_id: convertJobId,
            job_type: 'convert',
            goal: '等待未知前驱',
            status: 'converting',
            dependency_state: 'waiting',
            depends_on: [unknownId],
          }),
          job({
            job_id: readJobId,
            goal: '依赖校验失败',
            status: 'planned',
            dependency_state: 'blocked',
          }),
        ]}
        events={[]}
      />,
    );

    const waiting = screen.getByTestId(`job-${convertJobId}`);
    expect(
      within(waiting).getByLabelText('步骤状态：等待前驱'),
    ).toBeTruthy();
    expect(within(waiting).getByText('未知前驱')).toBeTruthy();
    expect(
      within(screen.getByTestId(`job-${readJobId}`)).getByLabelText(
        '步骤状态：被阻塞',
      ),
    ).toBeTruthy();
  });

  it('shows repair rounds, warning time and tool steps from SSE events', () => {
    const events: ExecutionEvent[] = [
      {
        ...baseEvent(1, '2026-11-29T08:00:01Z'),
        job_id: convertJobId,
        type: 'job.waiting',
        data: { depends_on: [readJobId] },
      },
      {
        ...baseEvent(2, '2026-11-29T08:00:02Z'),
        job_id: convertJobId,
        type: 'job.status',
        data: { status: 'repairing', dependency_state: 'ready' },
      },
      {
        ...baseEvent(3, '2026-11-29T08:00:03Z'),
        job_id: convertJobId,
        type: 'tool.started',
        data: { tool_name: 'document.read' },
      },
      {
        ...baseEvent(4, '2026-11-29T08:00:04Z'),
        job_id: convertJobId,
        type: 'tool.finished',
        data: {
          tool_name: 'document.read',
          status: 'succeeded',
          duration_ms: 120,
        },
      },
      {
        ...baseEvent(5, '2026-11-29T08:00:05Z'),
        job_id: convertJobId,
        type: 'validation.finished',
        data: { validator: 'text.encoding', status: 'warning' },
      },
      {
        ...baseEvent(6, '2026-11-29T08:00:06Z'),
        job_id: convertJobId,
        type: 'job.status',
        data: { status: 'validating', dependency_state: 'ready' },
      },
      {
        ...baseEvent(7, '2026-11-29T08:00:07Z'),
        job_id: convertJobId,
        type: 'job.status',
        data: { status: 'repairing', dependency_state: 'ready' },
      },
      {
        ...baseEvent(8, '2026-11-29T08:00:08Z'),
        job_id: convertJobId,
        type: 'job.status',
        data: { status: 'warning', dependency_state: 'ready' },
      },
    ];
    render(
      <JobDagTimeline
        jobs={[
          job({
            job_id: convertJobId,
            job_type: 'convert',
            goal: '转换并复核报告',
            status: 'warning',
            warnings: ['字体回退'],
            target_format: 'pdf',
          }),
        ]}
        events={events}
      />,
    );

    const node = screen.getByTestId(`job-${convertJobId}`);
    expect(within(node).getByText('修复 2 轮')).toBeTruthy();
    expect(within(node).getByText(/等待前驱自/)).toBeTruthy();
    expect(within(node).getByText('字体回退')).toBeTruthy();
    expect(within(node).getByText(/提示于/)).toBeTruthy();
    expect(within(node).getByText('读取文档')).toBeTruthy();
    expect(within(node).getByText(/120 ms/)).toBeTruthy();
  });

  it('makes partial success and a blocked dependency branch explicit', () => {
    const predecessor = job({
      job_id: readJobId,
      job_type: 'generate_from_scratch',
      goal: '生成季度报告 DOCX',
      result_artifact_id: artifactId,
      target_format: 'docx',
    });
    const blocked = job({
      job_id: convertJobId,
      job_type: 'convert',
      goal: '转换为 PDF',
      status: 'blocked',
      dependency_state: 'blocked',
      depends_on: [readJobId],
      blocked_reason: '前驱产物哈希校验失败',
      target_format: 'pdf',
    });

    render(
      <JobDagTimeline
        jobs={[predecessor, blocked]}
        events={[
          {
            ...baseEvent(1, '2026-11-29T08:01:00Z'),
            job_id: convertJobId,
            type: 'job.blocked',
            data: { blocked_reason: '前驱产物哈希校验失败' },
          },
        ]}
        publishedArtifactIds={[artifactId]}
      />,
    );

    expect(screen.getByText(/部分成功/)).toBeTruthy();
    const blockedNode = screen.getByTestId(`job-${convertJobId}`);
    expect(
      within(blockedNode).getByRole('note').textContent,
    ).toContain('前驱产物哈希校验失败');
    expect(
      within(blockedNode).getByText('生成季度报告 DOCX'),
    ).toBeTruthy();
    expect(
      within(blockedNode).getByText(/阻塞于/),
    ).toBeTruthy();
  });

  it('distinguishes waiting work and mixed interrupted/failed outcomes', () => {
    const { rerender } = render(
      <JobDagTimeline
        jobs={[
          job({
            job_id: readJobId,
            goal: '等待前驱的任务',
            status: 'waiting_dependency',
            dependency_state: 'waiting',
          }),
        ]}
        events={[]}
      />,
    );
    expect(screen.getByText('1 个步骤等待执行')).toBeTruthy();
    expect(screen.queryByText('1 个步骤处理中')).toBeNull();

    rerender(
      <JobDagTimeline
        jobs={[
          job({
            job_id: readJobId,
            goal: '中断任务',
            status: 'interrupted',
          }),
          job({
            job_id: convertJobId,
            goal: '失败任务',
            status: 'failed',
          }),
        ]}
        events={[]}
      />,
    );
    expect(screen.getByText(/1 个步骤中断/)).toBeTruthy();
    expect(screen.getByText(/1 个步骤失败/)).toBeTruthy();
  });
});
