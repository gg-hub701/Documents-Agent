import { Button, Empty, Spin, Tag } from 'antd';
import { useMemo, useState } from 'react';
import type { ReactNode } from 'react';

import { withoutWarningWording } from '../../lib/text/neutralize';

import type { SupportedFormat } from '../../lib/api/types';
import type { DownloadTarget } from '../results/downloads';
import { formatLabel, previewFamilyOf } from '../results/resultStatus';
import { isUuid } from './ids';
import { ImagePreview } from './ImagePreview';
import { PageViewer } from './PageViewer';
import { PreviewUnavailable } from './PreviewUnavailable';
import { TablePreview } from './TablePreview';
import { TextPreview } from './TextPreview';
import { usePreviewPage, usePreviewStore } from './previewStore';
import {
  loadOriginalPreviewManifest,
  loadOriginalPreviewTablePage,
  originalPreviewPageImageUrl,
} from './previewApi';
import {
  usePreviewManifest,
  usePreviewTablePage,
  type ManifestLoader,
  type TablePageLoader,
} from './usePreview';
import type { PreviewFailure } from './previewTypes';
import '../../styles/tokens.css';
import './preview.css';

const INVALID_ID_FAILURE: PreviewFailure = {
  reason: 'invalid_artifact_id',
  message: '产物标识无效，已停止预览请求',
  suggestion: '预览只接受后端签发的产物 UUID，请从结果区重新选择产物。',
  code: null,
  requestId: null,
};

export interface PreviewPanelProps {
  /** 所属任务；预览缓存键以此挂到 SSE 的 previews(taskId) 失效前缀下 */
  taskId?: string | null;
  /** 后端签发的产物 UUID；null 表示还没有可预览的内容 */
  artifactId: string | null;
  /** 任务内原稿 upload UUID；存在时优先使用原稿预览端点 */
  originalUploadId?: string | null;
  format?: SupportedFormat | null;
  label?: string;
  /** 预览不可用时的替代下载入口（由结果区传入，前端不自行拼路径） */
  download?: DownloadTarget | null;
  loadManifest?: ManifestLoader;
  loadTablePage?: TablePageLoader;
}

/**
 * 预览编排器（T24 骨架 + T41 完整预览）。
 *
 * 按产物格式选择预览器（Design.md §6.12）：
 * Word/PPT/PDF → 页面大图 + 缩略图；Excel/CSV → 只读表分页；MD/TXT → 安全文本块；图片 → 缩略图 + 元数据。
 * 任何一步失败都渲染 `PreviewUnavailable`，保证右栏永远不会白屏。
 */
export function PreviewPanel({
  taskId = null,
  artifactId,
  originalUploadId = null,
  format = null,
  label,
  download = null,
  loadManifest,
  loadTablePage,
}: PreviewPanelProps) {
  const setPage = usePreviewStore((state) => state.setPage);
  const previewId = originalUploadId ?? artifactId;
  const page = usePreviewPage(previewId);
  const [sheet, setSheet] = useState<string | null>(null);

  const validId = previewId !== null && isUuid(previewId);
  const originalManifestLoader = useMemo(
    () =>
      originalUploadId !== null && taskId !== null
        ? (id: string) => loadOriginalPreviewManifest(taskId, id)
        : null,
    [originalUploadId, taskId],
  );
  const originalTableLoader = useMemo(
    () =>
      originalUploadId !== null && taskId !== null
        ? (id: string, nextPage: number, nextSheet: string | null) =>
            loadOriginalPreviewTablePage(
              taskId,
              id,
              nextPage,
              nextSheet,
            )
        : null,
    [originalUploadId, taskId],
  );
  const { manifest, isLoading, failure, refresh, isFetching } = usePreviewManifest(
    validId ? previewId : null,
    loadManifest ?? originalManifestLoader ?? undefined,
    taskId,
  );

  const family = format === null ? (manifest?.kind ?? 'pages') : previewFamilyOf(format);
  const manifestTable = manifest?.table ?? null;
  const useManifestFirstPage = family === 'table' && page === 1 && sheet === null && manifestTable !== null;

  const {
    table: fetchedTable,
    isLoading: tableLoading,
    failure: tableFailure,
  } = usePreviewTablePage(
    previewId,
    page,
    sheet,
    family === 'table' && manifest !== null && !useManifestFirstPage,
    loadTablePage ?? originalTableLoader ?? undefined,
    taskId,
  );

  const header = (
    <div className="preview-panel-head">
      <div className="preview-panel-title">
        <strong>{label ?? '预览'}</strong>
        {format === null ? null : <Tag>{formatLabel(format)}</Tag>}
        {manifest !== null && manifest.contentSha256 !== '' ? (
          <span className="preview-hash" title="预览绑定产物内容哈希，避免展示旧预览">
            哈希 {manifest.contentSha256.slice(0, 10)}
          </span>
        ) : null}
      </div>
      <Button size="small" loading={isFetching} onClick={() => void refresh()}>
        刷新预览
      </Button>
    </div>
  );

  let body: ReactNode;

  if (previewId === null) {
    body = (
      <Empty
        image={Empty.PRESENTED_IMAGE_SIMPLE}
        description="选择结果或原稿后在此查看预览"
      />
    );
  } else if (!validId) {
    body = <PreviewUnavailable failure={INVALID_ID_FAILURE} download={download} />;
  } else if (isLoading) {
    body = (
      <div className="preview-loading" role="status">
        <Spin size="small" />
        <span>正在加载预览…</span>
      </div>
    );
  } else if (failure !== null) {
    body = (
      <PreviewUnavailable
        failure={failure}
        onRetry={() => void refresh()}
        download={download}
      />
    );
  } else if (manifest === null) {
    body = (
      <PreviewUnavailable
        failure={{
          reason: 'malformed',
          message: '预览数据为空',
          suggestion: '刷新预览；若持续为空，请以产物下载与验证摘要为准。',
          code: null,
          requestId: null,
        }}
        onRetry={() => void refresh()}
        download={download}
      />
    );
  } else if (family === 'table') {
    const table = useManifestFirstPage ? manifestTable : fetchedTable;
    if (tableFailure !== null) {
      body = (
        <PreviewUnavailable
          failure={tableFailure}
          onRetry={() => void refresh()}
          download={download}
          compact
        />
      );
    } else if (table === null) {
      body = (
        <div className="preview-loading" role="status">
          <Spin size="small" />
          <span>正在加载第 {page} 页表格…</span>
        </div>
      );
    } else {
      body = (
        <TablePreview
          table={table}
          loading={tableLoading}
          sheets={manifest.sheets}
          activeSheet={sheet ?? table.sheetName}
          onSheetChange={(next) => {
            setSheet(next);
            setPage(previewId, 1, null);
          }}
          onPageChange={(next) => setPage(previewId, next, null)}
          pageCount={manifest.pageCount}
        />
      );
    }
  } else if (family === 'text') {
    body =
      manifest.textBlocks.length > 0 ? (
        <TextPreview format={format === 'txt' ? 'txt' : 'md'} blocks={manifest.textBlocks} />
      ) : (
        <PreviewUnavailable
          failure={{
            reason: 'not_available',
            message: '该文件暂无可显示的文本块',
            suggestion: '刷新预览；或下载文件查看完整内容。',
            code: null,
            requestId: manifest.contentSha256 === '' ? null : manifest.contentSha256,
          }}
          onRetry={() => void refresh()}
          download={download}
          compact
        />
      );
  } else if (family === 'image') {
    body =
      manifest.image === null ? (
        <PreviewUnavailable
          failure={{
            reason: 'not_available',
            message: '该图片暂无可用的预览信息',
            suggestion: '刷新预览；或下载原图查看尺寸与方向。',
            code: null,
            requestId: null,
          }}
          onRetry={() => void refresh()}
          download={download}
          compact
        />
      ) : (
        <ImagePreview
          image={manifest.image}
          warnings={manifest.warnings}
          conversion={manifest.conversion}
          label={label}
          download={download}
        />
      );
  } else if (manifest.pageCount === null && manifest.pages.length === 0) {
    body = (
      <PreviewUnavailable
        failure={{
          reason: 'not_available',
          message: '该文档暂无可用的页面预览',
          suggestion: '页面渲染产物尚未就绪；可先下载文件查看完整内容。',
          code: null,
          requestId: manifest.contentSha256 === '' ? null : manifest.contentSha256,
        }}
        onRetry={() => void refresh()}
        download={download}
        compact
      />
    );
  } else {
    body = (
      <>
        <PageViewer
          artifactId={previewId}
          pageCount={manifest.pageCount}
          pages={manifest.pages}
          page={page}
          onPageChange={(next) => setPage(previewId, next, manifest.pageCount)}
          imageUrl={
            originalUploadId !== null && taskId !== null
              ? (id, current) =>
                  originalPreviewPageImageUrl(taskId, id, current)
              : undefined
          }
          label={label}
          download={download}
        />
        {manifest.warnings.length > 0 ? (
          <ul className="preview-warnings" aria-label="预览说明">
            {manifest.warnings.map((warning) => (
              <li
                key={`${warning.code}-${warning.message}`}
                className={`preview-warning ${warning.severity}`}
              >
                {withoutWarningWording(warning.message)}
              </li>
            ))}
          </ul>
        ) : null}
      </>
    );
  }

  return (
    <section className="preview-panel" data-testid="preview-panel" data-family={family}>
      {header}
      <div className="preview-panel-body">{body}</div>
    </section>
  );
}
