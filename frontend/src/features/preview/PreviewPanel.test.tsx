// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { normalizeTablePage } from './csvPreview';
import { PreviewPanel } from './PreviewPanel';
import { PreviewRequestError, previewFailureFromStatus } from './previewApi';
import { usePreviewStore } from './previewStore';
import type { PreviewManifest } from './previewTypes';
import { installJsdomStubs } from './testStubs';

const ARTIFACT_ID = '1f2e3d4c-5b6a-4798-8a21-1234567890ab';
const DOWNLOAD = {
  kind: 'artifact' as const,
  id: ARTIFACT_ID,
  label: '季度报告 PDF',
  href: `/api/v1/artifacts/${ARTIFACT_ID}/download`,
  warnings: [],
};

beforeAll(() => {
  installJsdomStubs();
});

beforeEach(() => {
  usePreviewStore.setState({ view: 'result', pageByArtifact: {}, selectedArtifactId: null });
});

afterEach(() => {
  cleanup();
});

function makeManifest(overrides: Partial<PreviewManifest> = {}): PreviewManifest {
  return {
    artifactId: ARTIFACT_ID,
    kind: 'pages',
    contentSha256: 'deadbeefdeadbeef',
    pageCount: 2,
    pages: [
      {
        page: 1,
        label: '第 1 页',
        thumbnailUrl: `/api/v1/artifacts/${ARTIFACT_ID}/preview/pages/1`,
        width: 800,
        height: 1100,
      },
      {
        page: 2,
        label: '第 2 页',
        thumbnailUrl: `/api/v1/artifacts/${ARTIFACT_ID}/preview/pages/2`,
        width: 800,
        height: 1100,
      },
    ],
    sheets: [],
    textBlocks: [],
    table: null,
    image: null,
    warnings: [],
    conversion: null,
    ...overrides,
  };
}

function renderWithQuery(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: 0 }, mutations: { retry: 0 } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe('预览降级状态（T41 验收：预览接口错误有可见降级）', () => {
  it('清单请求失败时显示原因、建议与替代下载入口', async () => {
    const loadManifest = vi.fn(async () => {
      throw new PreviewRequestError(previewFailureFromStatus(404, null));
    });

    renderWithQuery(
      <PreviewPanel
        artifactId={ARTIFACT_ID}
        format="pdf"
        label="季度报告 PDF"
        download={DOWNLOAD}
        loadManifest={loadManifest}
      />,
    );

    const degraded = await screen.findByTestId('preview-unavailable');
    expect(degraded.getAttribute('data-reason')).toBe('not_available');
    expect(degraded.textContent).toContain('该产物暂不支持预览');
    expect(degraded.textContent).toContain('下载文件在本地查看');
    expect(screen.getByRole('link', { name: '下载文件查看' }).getAttribute('href')).toBe(
      DOWNLOAD.href,
    );
    expect(screen.getByRole('button', { name: '重新加载预览' })).toBeTruthy();
  });

  it('非法产物标识不发请求，直接给出可见说明', async () => {
    const loadManifest = vi.fn(async () => makeManifest());

    renderWithQuery(
      <PreviewPanel artifactId="../../etc/passwd" format="pdf" loadManifest={loadManifest} />,
    );

    const degraded = await screen.findByTestId('preview-unavailable');
    expect(degraded.getAttribute('data-reason')).toBe('invalid_artifact_id');
    expect(degraded.textContent).toContain('产物标识无效');
    expect(loadManifest).not.toHaveBeenCalled();
  });

  it('没有选中产物时给出空态而不是空白面板', () => {
    renderWithQuery(<PreviewPanel artifactId={null} />);
    expect(screen.getByText('选择结果或原稿后在此查看预览')).toBeTruthy();
  });
});

describe('按产物格式选择预览器（Design.md §6.12）', () => {
  it('PDF/Word/PPT 走页面预览，并且只请求当前页大图', async () => {
    const loadManifest = vi.fn(async () => makeManifest());
    const { container } = renderWithQuery(
      <PreviewPanel artifactId={ARTIFACT_ID} format="pdf" loadManifest={loadManifest} />,
    );

    expect(await screen.findByTestId('page-viewer')).toBeTruthy();
    const images = Array.from(container.querySelectorAll('img'));
    // 当前页一张 + 缩略图栏按需加载
    expect(images.some((image) => image.getAttribute('src')?.endsWith('/preview/pages/1'))).toBe(
      true,
    );
    expect(images.every((image) => image.getAttribute('loading') === 'lazy')).toBe(true);
    expect(screen.getByText(/共 2 页/)).toBeTruthy();
  });

  it('CSV/XLSX 走只读表格预览，危险值按文本显示', async () => {
    const loadManifest = vi.fn(async () =>
      makeManifest({
        kind: 'table',
        pages: [],
        pageCount: 1,
        table: normalizeTablePage(
          {
            columns: [{ title: '订单号' }, { title: '金额' }],
            rows: [['A-1', '=SUM(A1:A2)']],
            page: 1,
            total_rows: 1,
          },
          1,
        ),
      }),
    );

    const { container } = renderWithQuery(
      <PreviewPanel artifactId={ARTIFACT_ID} format="csv" loadManifest={loadManifest} />,
    );

    expect(await screen.findByTestId('table-preview')).toBeTruthy();
    expect(container.textContent).toContain('=SUM(A1:A2)');
    expect(container.querySelector('a')).toBeNull();
  });

  it('MD/TXT 走安全文本预览并展示源码行号', async () => {
    const loadManifest = vi.fn(async () =>
      makeManifest({
        kind: 'text',
        pages: [],
        pageCount: null,
        textBlocks: [
          {
            blockId: 'b1',
            kind: 'heading',
            level: 1,
            text: '季度经营摘要',
            sourceLine: 1,
          },
          {
            blockId: 'b2',
            kind: 'paragraph',
            level: null,
            text: '<script>alert(1)</script>',
            sourceLine: 3,
          },
        ],
      }),
    );

    const { container } = renderWithQuery(
      <PreviewPanel artifactId={ARTIFACT_ID} format="md" loadManifest={loadManifest} />,
    );

    expect(await screen.findByTestId('text-preview')).toBeTruthy();
    expect(container.querySelectorAll('script')).toHaveLength(0);
    expect(container.textContent).toContain('季度经营摘要');
    expect(container.textContent).toContain('<script>alert(1)</script>');
  });

  it('图片走缩略图 + 元数据 + OCR 区域', async () => {
    const loadManifest = vi.fn(async () =>
      makeManifest({
        kind: 'image',
        pages: [],
        pageCount: null,
        image: {
          thumbnailUrl: '/thumb.webp',
          largeUrl: '/large.webp',
          logicalWidth: 1200,
          logicalHeight: 800,
          sourceWidth: 4000,
          sourceHeight: 3000,
          orientation: 6,
          colorMode: 'RGBA',
          hasAlpha: true,
          ocrRegions: [
            { text: '发票号码', confidence: 0.93, x: 0.1, y: 0.2, width: 0.3, height: 0.05 },
          ],
        },
      }),
    );

    const { container } = renderWithQuery(
      <PreviewPanel artifactId={ARTIFACT_ID} format="png" loadManifest={loadManifest} />,
    );

    expect(await screen.findByTestId('image-preview')).toBeTruthy();
    expect(container.textContent).toContain('1200×800');
    expect(container.textContent).toContain('EXIF 方向');
    expect(container.textContent).toContain('有（转换时按白底处理）');
    expect(screen.getByRole('note', { name: /发票号码/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: '加载大图' })).toBeTruthy();
  });

  it('清单提示在预览区常驻显示', async () => {
    const loadManifest = vi.fn(async () =>
      makeManifest({
        warnings: [
          { code: 'FONT_FALLBACK', message: '第 1 页字体回退为宋体', severity: 'warning' },
        ],
      }),
    );

    renderWithQuery(
      <PreviewPanel artifactId={ARTIFACT_ID} format="pdf" loadManifest={loadManifest} />,
    );

    expect(await screen.findByText('第 1 页字体回退为宋体')).toBeTruthy();
    expect(screen.getByLabelText('预览说明')).toBeTruthy();
  });
});
