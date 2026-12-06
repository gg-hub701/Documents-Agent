import { useEffect, useMemo, useState } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { formatBytes } from '../lib/format';
import { badgeOf, kindOf, shortHash, useDismiss } from '../lib/ui';
import { downloadArtifactFile } from '../lib/export';
import { isDeliverableArtifact } from '../lib/artifacts';
import { getPreview } from '../api/client';
import type { PreviewManifestDto } from '../api/client';
import type { Artifact, Job } from '../types';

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

function TableSheet({ manifest }: { manifest: PreviewManifestDto }) {
  const table = manifest.table;
  if (!table) return null;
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
        共 {table.total_rows} 行{table.sheet_name ? ` · ${table.sheet_name}` : ''}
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
  const switchRef = useDismiss(switchOpen, () => setSwitchOpen(false));

  const artifacts = (active?.artifacts ?? []).filter(isDeliverableArtifact);
  const current = useMemo(
    () =>
      artifacts.find((a) => a.artifact_id === state.selectedArtifactId) ??
      artifacts[artifacts.length - 1],
    [artifacts, state.selectedArtifactId],
  );

  useEffect(() => {
    if (!current) {
      setManifest(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setPreviewError(null);
    setManifest(null);
    getPreview(current.artifact_id)
      .then((data) => {
        if (!cancelled) setManifest(data);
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
  }, [current?.artifact_id]);

  useEffect(() => {
    actions.setUi({ previewPage: 1 });
  }, [current?.artifact_id]);

  if (!state.rightOpen) return null;

  const close = () => actions.setUi({ rightOpen: false });

  const download = () => {
    if (!current) return;
    const name = downloadArtifactFile(current);
    actions.toast(
      name ? `已开始下载 ${name}` : '该产物暂无可下载内容',
      name ? 'success' : 'info',
    );
  };

  const checks = current ? validationsOf(current, active?.jobs ?? []) : [];
  const sourceJob = current?.lineage?.source_job_id
    ? (active?.jobs ?? []).find((j) => j.job_id === current.lineage!.source_job_id)
    : undefined;

  const pageIndex = Math.min(
    Math.max(state.previewPage, 1),
    Math.max(manifest?.pages.length ?? 1, 1),
  );
  const pageEntry = manifest?.pages[pageIndex - 1];

  return (
    <aside className="canvas" aria-label="文档预览">
      <header className="canvas-head">
        <div className="canvas-file">
          {current ? (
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
          ) : (
            <span className="faint" style={{ fontSize: 12.5, paddingLeft: 6 }}>
              暂无文件
            </span>
          )}

          {switchOpen && current && (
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
            disabled={!current}
          >
            <Icon name="download" size={16} />
          </button>
          <button
            className={`icon-btn ${inspect ? 'on' : ''}`}
            onClick={() => setInspect((v) => !v)}
            title="检查与来源"
            aria-label="检查与来源"
            disabled={!current}
          >
            <Icon name="shield" size={16} />
          </button>
          <button className="icon-btn" onClick={close} title="收起" aria-label="收起">
            <Icon name="close" size={16} />
          </button>
        </div>
      </header>

      <div className="canvas-scroll">
        {!current ? (
          <div className="canvas-empty">
            <Icon name="folder" size={26} />
            <div className="t">结果会出现在这里</div>
            <div className="d">任务完成后，交付的文件会在这里打开预览。</div>
          </div>
        ) : (
          <>
            {inspect && (
              <section className="inspect">
                <button className="inspect-head" onClick={() => setInspect(false)}>
                  <Icon name="shield" size={13} />
                  检查与来源
                  <span className="count">{checks.length} 项验证</span>
                  <span className="spacer" />
                  <Icon name="chevron-down" size={12} />
                </button>
                <div className="inspect-body">
                  <div className="inspect-sub">来源</div>
                  <div className="inspect-row">
                    <Icon name="doc" size={12} />
                    <span>
                      {sourceJob?.goal ?? '由当前任务直接生成'}
                      {current.lineage?.conversion ? ` · ${current.lineage.conversion}` : ''}
                    </span>
                  </div>
                  <div className="inspect-row">
                    <Icon name="link" size={12} />
                    <span className="mono">{shortHash(current.sha256, 16)}</span>
                  </div>
                  {current.warning && (
                    <div className="inspect-row warn">
                      <Icon name="alert" size={12} />
                      <span>{current.warning}</span>
                    </div>
                  )}
                  <div className="inspect-sub">验证</div>
                  {checks.length === 0 && (
                    <div className="inspect-row">
                      <span>该文件没有附加验证记录</span>
                    </div>
                  )}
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

            {!loading && !previewError && manifest?.kind === 'table' && (
              <TableSheet manifest={manifest} />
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
