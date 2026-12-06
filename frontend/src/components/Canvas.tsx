import { useEffect, useMemo, useState } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { formatBytes } from '../lib/format';
import { badgeOf, kindOf, shortHash, useDismiss } from '../lib/ui';
import { downloadArtifactFile } from '../lib/export';
import { isDeliverableArtifact } from '../lib/artifacts';
import {
  getPreview,
  getPreviewPage,
  getUploadPreview,
  getUploadPreviewPage,
  resultGroupDownloadUrl,
  taskArchiveUrl,
} from '../api/client';
import { ConversionSummary } from './ConversionSummary';
import { LineageChain } from './LineageChain';
import type { PreviewManifestDto, PreviewTablePageDto } from '../api/client';
import type { Artifact, Job } from '../types';

const MACHINE_CODE = /^[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*$/;

/** 机器码（如 DOCX_UNSUPPORTED_OBJECT）不直接展示给用户。 */
function friendlyWarning(value: string): string {
  return MACHINE_CODE.test(value.trim()) ? "文档里有部分内容暂不支持处理" : value;
}

function validationsOf(art: Artifact, jobs: Job[]) {
  return jobs.find((j) => j.job_id === art.job_id)?.validations ?? [];
}

function TextSheet({ manifest }: { manifest: PreviewManifestDto }) {
  return (
    <div className="sheet">
      {manifest.text_blocks.map((block) => {
        if (block.kind === 'heading') {
          const Tag = (`h${Math.min(block.level ?? 2, 4)}`) as 'h2' | 'h3' | 'h4';
          return <Tag key={block.block_id}>{block.text}</Tag>;
        }
        if (block.kind === 'list_item') {
          return (
            <p key={block.block_id} className="sheet-list-item">
              ·&nbsp;{block.text}
            </p>
          );
        }
        if (block.kind === 'quote') {
          return (
            <blockquote key={block.block_id} className="sheet-quote">
              {block.text}
            </blockquote>
          );
        }
        if (block.kind === 'code') {
          return (
            <pre key={block.block_id} className="sheet-code">
              {block.text}
            </pre>
          );
        }
        if (block.kind === 'divider') {
          return <hr key={block.block_id} />;
        }
        return <p key={block.block_id}>{block.text}</p>;
      })}
    </div>
  );
}

function TableSheet({
  table,
  page,
  onPage,
}: {
  table: PreviewTablePageDto;
  page: number;
  onPage: (page: number) => void;
}) {
  const totalPages = Math.max(Math.ceil(table.total_rows / Math.max(table.rows.length, 1)), 1);
  return (
    <div className="sheet sheet-table">
      <table>
        <thead>
          <tr>
            {table.columns.map((column) => (
              <th key={column.key}>{column.title}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, index) => (
            <tr key={index}>
              {row.map((cell, cellIndex) => (
                <td key={cellIndex}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="sheet-foot">
        <span>
          共 {table.total_rows} 行{table.sheet_name ? ` · ${table.sheet_name}` : ''}
          {table.header_truncated ? ' · 表头已截断' : ''}
        </span>
        {totalPages > 1 && (
          <span className="sheet-pager">
            <button className="icon-btn" onClick={() => onPage(page - 1)} disabled={page <= 1} aria-label="上一页">
              <Icon name="chevron-left" size={13} />
            </button>
            <span className="faint">
              {page} / {totalPages}
            </span>
            <button className="icon-btn" onClick={() => onPage(page + 1)} disabled={page >= totalPages} aria-label="下一页">
              <Icon name="chevron-right" size={13} />
            </button>
          </span>
        )}
      </div>
    </div>
  );
}

export function Canvas() {
  const { state, active, actions } = useApp();
  const [switchOpen, setSwitchOpen] = useState(false);
  const [inspect, setInspect] = useState(false);
  const [manifest, setManifest] = useState<PreviewManifestDto | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [tablePage, setTablePage] = useState<PreviewTablePageDto | null>(null);
  const [sheet, setSheet] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const switchRef = useDismiss(switchOpen, () => setSwitchOpen(false));

  const artifacts = (active?.artifacts ?? []).filter(isDeliverableArtifact);
  const jobs = active?.jobs ?? [];
  const uploads = active?.uploads ?? [];
  const current = useMemo(
    () =>
      artifacts.find((a) => a.artifact_id === state.selectedArtifactId) ??
      artifacts[artifacts.length - 1],
    [artifacts, state.selectedArtifactId],
  );
  const upload = useMemo(
    () =>
      state.previewUploadId
        ? (uploads.find(
            (item) =>
              item.file_id === state.previewUploadId || item.upload_id === state.previewUploadId,
          ) ?? null)
        : null,
    [uploads, state.previewUploadId],
  );
  const showingUpload = Boolean(upload);

  useEffect(() => {
    if (!current && !upload) {
      setManifest(null);
      setTablePage(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setPreviewError(null);
    setManifest(null);
    setTablePage(null);
    setSheet(null);
    setPage(1);
    const taskId = active?.id ?? '';
    const request =
      upload && taskId && !taskId.startsWith('local-')
        ? getUploadPreview(taskId, upload.upload_id)
        : current
          ? getPreview(current.artifact_id)
          : Promise.reject(new Error('nothing to preview'));
    request
      .then((data) => {
        if (cancelled) return;
        setManifest(data);
        if (data.kind === 'table') {
          setTablePage(data.table ?? null);
          setSheet(data.table?.sheet_name ?? data.sheets[0]?.name ?? null);
        }
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setPreviewError(error instanceof Error ? error.message : '预览加载失败');
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [current?.artifact_id, upload?.upload_id, active?.id]);

  useEffect(() => {
    actions.setUi({ previewPage: 1 });
  }, [current?.artifact_id, upload?.upload_id]);

  const loadTable = (nextSheet: string | null, nextPage: number) => {
    const taskId = active?.id ?? '';
    if (!taskId) return;
    setSheet(nextSheet);
    setPage(nextPage);
    const request =
      upload && !taskId.startsWith('local-')
        ? getUploadPreviewPage(taskId, upload.upload_id, nextPage, nextSheet)
        : current
          ? getPreviewPage(current.artifact_id, nextPage, nextSheet)
          : null;
    if (!request) return;
    setLoading(true);
    request
      .then((data) => setTablePage(data))
      .catch((error: unknown) =>
        setPreviewError(error instanceof Error ? error.message : '预览加载失败'),
      )
      .finally(() => setLoading(false));
  };

  if (!state.rightOpen) return null;

  const close = () => actions.setUi({ rightOpen: false });

  const download = () => {
    if (!current || showingUpload) return;
    const name = downloadArtifactFile(current);
    actions.toast(
      name ? `已开始下载 ${name}` : '该产物暂无可下载内容',
      name ? 'success' : 'info',
    );
  };

  const currentJob = jobs.find((job) => job.job_id === current?.job_id);
  const checks = current ? validationsOf(current, jobs) : [];

  const openUrl = (url: string) => {
    window.open(url, '_blank', 'noopener');
  };

  const downloadGroup = () => {
    if (!current?.result_group_id) {
      actions.toast('这个文件没有对应的结果组', 'info');
      return;
    }
    openUrl(resultGroupDownloadUrl(current.result_group_id));
    actions.toast('已开始打包下载这组结果', 'success');
  };

  const downloadAll = () => {
    if (!active || active.id.startsWith('local-')) {
      actions.toast('任务还没保存，暂不能批量下载', 'info');
      return;
    }
    openUrl(taskArchiveUrl(active.id));
    actions.toast('已开始打包下载全部交付', 'success');
  };

  const pageIndex = Math.min(
    Math.max(state.previewPage, 1),
    Math.max(manifest?.pages.length ?? 1, 1),
  );
  const pageEntry = manifest?.pages[pageIndex - 1];

  return (
    <aside className="canvas" aria-label="文档预览">
      <header className="canvas-head">
        <div className="canvas-file">
          {current || upload ? (
            showingUpload && upload ? (
              <span className="canvas-file-static">
                <span className={`file-kind ${kindOf(upload.format)}`}>
                  {badgeOf(upload.format)}
                </span>
                <span className="name ellipsis">{upload.original_name}</span>
                <span className="faint">原件只读</span>
              </span>
            ) : current ? (
              <button
                className="canvas-file-btn"
                onClick={() => setSwitchOpen((v) => !v)}
                aria-expanded={switchOpen}
              >
                <span className={`file-kind ${kindOf(current.format)}`}>
                  {badgeOf(current.format)}
                </span>
                <span className="name ellipsis">{current.label}</span>
                <Icon name="chevron-down" size={13} className="chev" />
              </button>
            ) : null
          ) : (
            <span className="faint" style={{ fontSize: 12.5, paddingLeft: 6 }}>
              暂无文件
            </span>
          )}

          {switchOpen && current && !showingUpload && (
            <div className="menu canvas-menu" ref={switchRef}>
              <div className="menu-label">本次交付 · {artifacts.length} 个文件</div>
              {artifacts.map((a) => (
                <button
                  key={a.artifact_id}
                  className={`menu-item ${a.artifact_id === current.artifact_id ? 'active' : ''}`}
                  onClick={() => {
                    actions.setUi({ selectedArtifactId: a.artifact_id });
                    setSwitchOpen(false);
                  }}
                >
                  <span className={`file-kind ${kindOf(a.format)}`}>{badgeOf(a.format)}</span>
                  <span style={{ minWidth: 0, flex: 1 }}>
                    <span className="ellipsis" style={{ display: 'block', fontSize: 12.5 }}>
                      {a.label}
                    </span>
                    <span className="file-meta">
                      {formatBytes(a.size_bytes)}
                      {a.warning ? ' · 有警告' : ''}
                    </span>
                  </span>
                  {a.artifact_id === current.artifact_id && <Icon name="check" size={13} />}
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="canvas-actions">
          <button
            className="icon-btn"
            onClick={download}
            title="下载"
            aria-label="下载"
            disabled={!current || showingUpload}
          >
            <Icon name="download" size={16} />
          </button>
          <button
            className={`icon-btn ${inspect ? 'on' : ''}`}
            onClick={() => setInspect((v) => !v)}
            title="检查与来源"
            aria-label="检查与来源"
            disabled={!current || showingUpload}
          >
            <Icon name="shield" size={16} />
          </button>
          <button className="icon-btn" onClick={close} title="收起" aria-label="收起">
            <Icon name="close" size={16} />
          </button>
        </div>
      </header>

      <div className="canvas-scroll">
        {!current && !upload ? (
          <div className="canvas-empty">
            <Icon name="folder" size={26} />
            <div className="t">结果会出现在这里</div>
            <div className="d">任务完成后，交付的文件会在这里打开预览。</div>
          </div>
        ) : (
          <>
            {!showingUpload && current && (
              <ConversionSummary
                artifact={current}
                job={currentJob}
                uploads={uploads}
                manifest={manifest}
              />
            )}

            {inspect && !showingUpload && current && (
              <section className="inspect">
                <button className="inspect-head" onClick={() => setInspect(false)}>
                  <Icon name="shield" size={13} />
                  检查与来源
                  <span className="count">{checks.length} 项验证</span>
                  <span className="spacer" />
                  <Icon name="chevron-down" size={12} />
                </button>
                <div className="inspect-body">
                  <div className="inspect-sub">血缘</div>
                  <LineageChain
                    artifact={current}
                    job={currentJob}
                    jobs={jobs}
                    uploads={uploads}
                  />
                  <div className="inspect-row">
                    <Icon name="link" size={12} />
                    <span className="mono">{shortHash(current.sha256, 16)}</span>
                    {current.lineage?.conversion && (
                      <span className="faint">· {current.lineage.conversion}</span>
                    )}
                  </div>

                  <div className="inspect-sub">下载</div>
                  <div className="inspect-downloads">
                    <button className="btn btn-sm" onClick={download}>
                      <Icon name="download" size={12} /> 此文件
                    </button>
                    {current.result_group_id && (
                      <button className="btn btn-sm" onClick={downloadGroup}>
                        <Icon name="folder" size={12} /> 本组打包
                      </button>
                    )}
                    <button className="btn btn-sm" onClick={downloadAll}>
                      <Icon name="folder" size={12} /> 全部交付
                    </button>
                  </div>
                  {current.warning && (
                    <div className="inspect-row warn">
                      <Icon name="alert" size={12} />
                      <span>{friendlyWarning(current.warning)}</span>
                    </div>
                  )}
                  {checks.length > 0 && <div className="inspect-sub">验证</div>}
                  {checks.map((c) => (
                    <div
                      className={`inspect-row ${c.status === 'failed' ? 'err' : c.status === 'warning' ? 'warn' : ''}`}
                      key={c.id}
                    >
                      <Icon
                        name={
                          c.status === 'failed'
                            ? 'close'
                            : c.status === 'warning'
                              ? 'alert'
                              : 'check'
                        }
                        size={12}
                      />
                      <span>
                        {c.label}
                        {c.summary ? ` · ${c.summary}` : ''}
                      </span>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {loading && (
              <div className="canvas-empty" style={{ minHeight: 240 }}>
                <div className="d">正在生成预览…</div>
              </div>
            )}

            {!loading && previewError && (
              <div className="canvas-empty" style={{ minHeight: 240 }}>
                <Icon name="alert" size={22} />
                <div className="d">{previewError}</div>
                <div className="d">该文件仍可通过右上角下载查看。</div>
              </div>
            )}

            {!loading && !previewError && manifest?.kind === 'pages' && (
              <>
                <div className="sheet sheet-page">
                  {pageEntry ? (
                    <img src={pageEntry.thumbnail_url} alt={`第 ${pageEntry.page} 页`} />
                  ) : (
                    <div className="canvas-empty" style={{ minHeight: 200 }}>
                      <div className="d">该文件还没有可显示的页面。</div>
                    </div>
                  )}
                </div>
                {(manifest.pages.length ?? 0) > 1 && (
                  <div className="canvas-foot">
                    <button
                      className="icon-btn"
                      onClick={() => actions.setUi({ previewPage: Math.max(pageIndex - 1, 1) })}
                      disabled={pageIndex <= 1}
                      aria-label="上一页"
                    >
                      <Icon name="chevron-left" size={14} />
                    </button>
                    <span className="faint">
                      {pageIndex} / {manifest.pages.length}
                    </span>
                    <button
                      className="icon-btn"
                      onClick={() =>
                        actions.setUi({
                          previewPage: Math.min(pageIndex + 1, manifest.pages.length),
                        })
                      }
                      disabled={pageIndex >= manifest.pages.length}
                      aria-label="下一页"
                    >
                      <Icon name="chevron-right" size={14} />
                    </button>
                  </div>
                )}
              </>
            )}

            {!loading && !previewError && manifest?.kind === 'table' && tablePage && (
              <>
                {(manifest.sheets?.length ?? 0) > 1 && (
                  <div className="sheet-tabs" role="tablist" aria-label="工作表">
                    {manifest.sheets.map((item) => (
                      <button
                        key={item.index}
                        role="tab"
                        aria-selected={(sheet ?? tablePage.sheet_name) === item.name}
                        className={`sheet-tab ${(sheet ?? tablePage.sheet_name) === item.name ? 'active' : ''}`}
                        onClick={() => loadTable(item.name, 1)}
                      >
                        {item.name}
                        <span className="sheet-tab__count">{item.row_count}</span>
                      </button>
                    ))}
                  </div>
                )}
                <TableSheet table={tablePage} page={page} onPage={(next) => loadTable(sheet, next)} />
              </>
            )}

            {!loading && !previewError && manifest?.kind === 'text' && (
              <TextSheet manifest={manifest} />
            )}

            {!loading && !previewError && manifest?.kind === 'image' && manifest.image && (
              <div className="sheet sheet-page">
                <img
                  src={manifest.image.large_url ?? manifest.image.thumbnail_url}
                  alt={current.label}
                />
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}
