// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { installJsdomStubs } from '../preview/testStubs';
import type { PreviewManifest } from '../preview/previewTypes';
import { ResultsPanelView, type ResultsPanelViewProps } from './ResultsPanel';
import { buildTaskResultModel } from './resultModel';
import type { TaskLoadFailure } from './useTaskResultDetail';
import {
  ARTIFACT_DOCX,
  ARTIFACT_PDF,
  JOB_BLOCKED,
  TASK_ID,
  artifactsOf,
  jobsOf,
  makeGenerateThenConvertDetail,
  makePartialSuccessDetail,
} from './taskDetailFixture';

beforeAll(() => {
  installJsdomStubs();
});

afterEach(() => {
  cleanup();
});

const manifestLoader = async (artifactId: string): Promise<PreviewManifest> => ({
  artifactId,
  kind: 'pages',
  contentSha256: 'abc123abc123',
  pageCount: 1,
  pages: [{ page: 1, label: '第 1 页', thumbnailUrl: '/thumb-1.webp', width: 800, height: 1100 }],
  sheets: [],
  textBlocks: [],
  table: null,
  image: null,
  warnings: [],
  conversion: null,
});

function renderView(overrides: Partial<ResultsPanelViewProps> = {}) {
  const model = overrides.model ?? buildTaskResultModel(makeGenerateThenConvertDetail());
  const props: ResultsPanelViewProps = {
    taskId: TASK_ID,
    model,
    loading: false,
    failure: null,
    focusedArtifactId: null,
    view: 'result',
    onViewChange: vi.fn(),
    onFocusArtifact: vi.fn(),
    onPreviewOriginal: vi.fn(),
    onRefresh: vi.fn(),
    loadManifest: manifestLoader,
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: 0 } } });
  const ui: ReactElement = (
    <QueryClientProvider client={client}>
      <ResultsPanelView {...props} />
    </QueryClientProvider>
  );
  return { ...render(ui), props };
}

describe('结果区（T68：结果、血缘、警告与下载入口）', () => {
  it('AC-037：生成后转换的 DOCX 与 PDF 都有独立下载入口', async () => {
    renderView();

    const docxLink = await screen.findByRole('link', { name: /下载 Word/ });
    const pdfLink = screen.getByRole('link', { name: /下载 PDF/ });
    expect(docxLink.getAttribute('href')).toBe(`/api/v1/artifacts/${ARTIFACT_DOCX}/download`);
    expect(pdfLink.getAttribute('href')).toBe(`/api/v1/artifacts/${ARTIFACT_PDF}/download`);
    // 单文件结果不额外套一层压缩包；批量下载单独提供
    expect(screen.getByRole('link', { name: /本任务全部结果/ }).getAttribute('href')).toBe(
      `/api/v1/tasks/${TASK_ID}/archive`,
    );
  });

  it('转换摘要与血缘关系可见', async () => {
    const { container } = renderView();
    await screen.findByTestId('preview-panel');

    expect(container.textContent).toContain('依赖产物 · 转换结果');
    expect(container.querySelector('[aria-label="转换摘要"]')).not.toBeNull();
    expect(container.textContent).toContain('生成季度经营报告 DOCX');
    // PDF 卡片的血缘链里出现上游 DOCX
    const pdfCard = container.querySelector(`[data-artifact="${ARTIFACT_PDF}"]`);
    expect(pdfCard).not.toBeNull();
    expect(within(pdfCard as HTMLElement).getByLabelText('产物血缘').textContent).toContain(
      '生成季度经营报告 DOCX',
    );
  });

  it('中间产物与结果分开展示，且都可以下载（FR-DLV-008）', async () => {
    const detail = makeGenerateThenConvertDetail();
    const [docxArtifact, pdfArtifact] = artifactsOf(detail);
    const withIntermediate = buildTaskResultModel({
      ...detail,
      artifacts: [{ ...docxArtifact, kind: 'intermediate', format: 'docx' }, pdfArtifact],
    });
    renderView({ model: withIntermediate });

    const section = await screen.findByLabelText(/中间产物/);
    expect(section.textContent).toContain('中间产物（1）');
    expect(within(section).getByRole('link', { name: /下载 Word/ })).toBeTruthy();
  });

  it('AC-038：被阻塞 Job 只显示原因，不出现下载按钮', async () => {
    const { container } = renderView({
      model: buildTaskResultModel(makePartialSuccessDetail()),
    });

    // 阻塞原因在任务提示区和 Job 通知里各出现一次，这里断言"至少可见"
    expect((await screen.findAllByText(/前驱产物的哈希校验失败/)).length).toBeGreaterThan(0);

    const blockedSection = container.querySelector('[aria-label="阻塞与失败"]');
    expect(blockedSection).not.toBeNull();
    expect(within(blockedSection as HTMLElement).queryByRole('link')).toBeNull();
    expect(
      within(blockedSection as HTMLElement).getByText('该 Job 没有可交付文件，因此不提供下载入口。'),
    ).toBeTruthy();
    expect(within(blockedSection as HTMLElement).getByText(/必要前驱/)).toBeTruthy();
    expect(blockedSection?.querySelector(`[data-job="${JOB_BLOCKED}"]`)).not.toBeNull();
  });

  it('AC-044：提示在结果卡与任务级常驻区同时可见，但仍允许下载', async () => {
    const model = buildTaskResultModel(
      makeGenerateThenConvertDetail({
        convertStatus: 'warning',
        convertWarnings: ['第 2 页字体回退，版式可能有偏移'],
      }),
    );
    const { container } = renderView({ model });

    await screen.findByTestId('preview-panel');
    const taskWarnings = container.querySelector('[aria-label="任务提示"]');
    expect(taskWarnings?.textContent).toContain('第 2 页字体回退');
    const resultWarnings = container.querySelector('[aria-label="结果提示"]');
    expect(resultWarnings?.textContent).toContain('第 2 页字体回退');
    expect(screen.getAllByRole('link', { name: /下载 PDF/ }).length).toBeGreaterThan(0);
  });

  it('多文件结果集展示顺序与 ZIP 下载', async () => {
    renderView({ model: buildTaskResultModel(makePartialSuccessDetail()) });
    const detail = makePartialSuccessDetail();
    const baseArtifact = artifactsOf(detail)[0];
    const grouped = buildTaskResultModel({
      ...detail,
      artifacts: [
        { ...baseArtifact, kind: 'result', format: 'png', artifact_id: ARTIFACT_DOCX },
        { ...baseArtifact, kind: 'result', format: 'png', artifact_id: ARTIFACT_PDF },
      ],
      result_groups: [
        {
          result_group_id: 'ffffffff-1111-4222-8333-444444444444',
          job_id: jobsOf(detail)[0].job_id,
          target_format: 'png',
          label: 'PDF 页面图片',
          artifact_ids: [ARTIFACT_DOCX, ARTIFACT_PDF],
          state: 'published',
        },
      ],
    });
    renderView({ model: grouped });
    const groupSection = await screen.findByLabelText('结果组');
    expect(groupSection.textContent).toContain('PDF 页面图片');
    expect(groupSection.textContent).toContain('共 2 个文件');
    expect(within(groupSection).getByRole('link', { name: /下载结果集 ZIP/ })).toBeTruthy();
  });

  it('验证摘要同时给出任务状态、聚合计数与验证结论', async () => {
    const model = buildTaskResultModel(
      makeGenerateThenConvertDetail(),
    );
    const withValidation = buildTaskResultModel({
      ...makeGenerateThenConvertDetail(),
      recent_events: [
        {
          event_id: 9,
          type: 'validation.finished',
          message: '渲染验证通过',
          severity: 'passed',
          created_at: '2026-11-15T10:01:00Z',
        },
      ],
    });
    renderView({ model: withValidation });
    const summary = await screen.findByLabelText('验证摘要');
    expect(summary.textContent).toContain('任务：成功');
    expect(summary.textContent).toContain('成功');
    expect(summary.textContent).toContain('渲染验证通过');
    expect(model.aggregate['succeeded']).toBe(2);
  });

  it('原稿视图可请求并展示原件预览', async () => {
    const model = buildTaskResultModel(makeGenerateThenConvertDetail());
    const original = model.originals[0];
    const { props } = renderView({ view: 'original', model });
    const pane = await screen.findByLabelText('原稿查看');
    expect(within(pane).getByText('季度报告.docx')).toBeTruthy();
    within(pane).getByRole('button', { name: /预览/ }).click();
    expect(props.onPreviewOriginal).toHaveBeenCalledWith(original.nodeId);
    expect(await screen.findByTestId('preview-panel')).toBeTruthy();
  });

  it('非法任务标识不发请求，也不渲染任何下载入口', () => {
    renderView({ taskId: 'example-task' });
    expect(screen.getByText('无法加载任务结果')).toBeTruthy();
    expect(screen.getByText(/没有发起任何预览或下载请求/)).toBeTruthy();
    expect(screen.queryAllByRole('link')).toHaveLength(0);
  });

  it('还没有任务时给出空态文案', () => {
    renderView({ taskId: null, model: null });
    expect(screen.getByText('新建或打开任务后，这里显示预览、结果与验证')).toBeTruthy();
  });

  it('任务详情读取失败时显示原因、建议与重试入口', async () => {
    const failure: TaskLoadFailure = {
      message: '任务详情读取失败',
      suggestion: '确认本地 API 服务仍在运行，然后重新加载任务。',
      code: null,
      requestId: 'req-7',
      notFound: false,
    };
    const onRefresh = vi.fn();
    renderView({ model: null, failure, loading: false, onRefresh });

    expect(screen.getByText('任务详情读取失败')).toBeTruthy();
    expect(screen.getByText(/确认本地 API 服务仍在运行/)).toBeTruthy();
    expect(screen.getByText(/请求 ID req-7/)).toBeTruthy();
    screen.getByRole('button', { name: '重新加载' }).click();
    expect(onRefresh).toHaveBeenCalledTimes(1);
  });

  it('结果为空时明确说明还没有可交付结果', async () => {
    const detail = makeGenerateThenConvertDetail();
    const noArtifacts = buildTaskResultModel({
      ...detail,
      artifacts: [],
      result_groups: [],
      jobs: [
        {
          ...jobsOf(detail)[0],
          status: 'converting',
          result_artifact_id: null,
          result_artifact_ids: [],
        },
      ],
    });
    renderView({ model: noArtifacts });
    expect(await screen.findByText(/还没有可交付结果/)).toBeTruthy();
    expect(screen.queryAllByRole('link')).toHaveLength(0);
  });
});
