import { useEffect, useRef } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { taskArchiveUrl } from '../api/client';
import { exportSession, downloadArtifactsZip } from '../lib/export';
import { isDeliverableArtifact } from '../lib/artifacts';
import type { ExportFormat } from '../types';

const EXPORT_FORMATS: { value: ExportFormat; label: string; note: string }[] = [
  { value: 'pdf', label: 'PDF', note: '排版稳定的报告，适合直接发送' },
  { value: 'md', label: 'Markdown', note: '保留标题层级与表格结构' },
  { value: 'xlsx', label: 'Excel', note: '按行导出指标与清单' },
  { value: 'txt', label: '纯文本', note: '无格式，便于二次处理' },
  { value: 'csv', label: 'CSV', note: '仅结构化字段，适合导入系统' },
];

export function Modal({
  title, subtitle, children, footer, onClose, width = 460,
}: {
  title: string;
  subtitle?: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
  onClose: () => void;
  width?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    ref.current?.querySelector<HTMLElement>('input, button, select')?.focus();
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div className="modal-overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal" style={{ width }} role="dialog" aria-modal="true" aria-label={title} ref={ref}>
        <header className="modal-head">
          <div>
            <h2>{title}</h2>
            {subtitle && <p>{subtitle}</p>}
          </div>
          <button className="icon-btn" onClick={onClose} aria-label="关闭"><Icon name="close" size={16} /></button>
        </header>
        <div className="modal-body">{children}</div>
        {footer && <footer className="modal-foot">{footer}</footer>}
      </div>
    </div>
  );
}

export function Dialogs() {
  const { state, active, actions } = useApp();
  const close = () => actions.showDialog(null);
  const target = state.sessions.find((s) => s.id === state.dialogTarget) ?? active;

  if (!state.dialog) return null;
  if (state.dialog === 'share' && active) return <ShareDialog onClose={close} />;
  if (state.dialog === 'export' && active) return <ExportDialog onClose={close} />;
  if (state.dialog === 'delete' && target) return <DeleteDialog onClose={close} sessionId={target.id} title={target.title} />;
  if (state.dialog === 'help') return <HelpDialog onClose={close} />;
  return null;
}

function ShareDialog({ onClose }: { onClose: () => void }) {
  const { active, actions } = useApp();
  const hasTask = Boolean(active && !active.id.startsWith('local-'));
  const url = hasTask
    ? new URL(taskArchiveUrl(active!.id), window.location.origin).toString()
    : '';

  const copy = () => {
    if (!url) return;
    void navigator.clipboard?.writeText(url).then(
      () => actions.toast('归档地址已复制', 'success'),
      () => actions.toast('复制失败，请手动选择', 'error'),
    );
  };

  return (
    <Modal
      title="交付与归档"
      subtitle="当前是本机单用户工作台，结果通过下载或归档文件交付。"
      onClose={onClose}
      footer={<button className="btn btn-solid" onClick={onClose}>知道了</button>}
    >
      {hasTask ? (
        <div className="field">
          <label>任务归档地址</label>
          <div className="copy-row">
            <input className="input mono" readOnly value={url} onFocus={(e) => e.currentTarget.select()} />
            <button className="btn" onClick={copy}><Icon name="copy" size={13} />复制</button>
          </div>
        </div>
      ) : (
        <p className="modal-note">先在左侧选择一个任务，再复制它的归档地址。</p>
      )}
      <p className="modal-note">
        归档地址指向本机服务，只有与你同一网络、且服务保持运行时才能打开。公网只读分享需要部署到服务器并开启鉴权，当前版本不提供。
      </p>
    </Modal>
  );
}

function ExportDialog({ onClose }: { onClose: () => void }) {
  const { active, actions } = useApp();
  if (!active) return null;
  const artifacts = (active.artifacts ?? []).filter(isDeliverableArtifact);

  return (
    <Modal title="导出记录" subtitle="导出的内容来自当前任务的执行记录，不影响已交付产物。" onClose={onClose}>
      <div className="export-list">
        {EXPORT_FORMATS.map((f) => (
          <button
            key={f.value}
            className="export-row"
            onClick={() => {
              exportSession(active, f.value);
              actions.toast(`已导出 ${f.label}`, 'success');
              onClose();
            }}
          >
            <span className="export-label">{f.label}</span>
            <span className="export-note">{f.note}</span>
            <Icon name="download" size={14} className="export-icon" />
          </button>
        ))}
      </div>
      <div className="field" style={{ marginTop: 18 }}>
        <label>批量下载</label>
        <button
          className="btn btn-solid"
          style={{ width: '100%', justifyContent: 'space-between' }}
          disabled={artifacts.length === 0}
          onClick={() => {
            const n = downloadArtifactsZip(active);
            actions.toast(n > 0 ? `已打包 ${n} 个产物` : '暂无可下载产物', n > 0 ? 'success' : 'info');
            if (n > 0) onClose();
          }}
        >
          <span>{artifacts.length ? `下载全部产物 · ${artifacts.length} 个` : '暂无可下载产物'}</span>
          <Icon name="download" size={14} />
        </button>
      </div>
    </Modal>
  );
}

function DeleteDialog({ sessionId, title, onClose }: { sessionId: string; title: string; onClose: () => void }) {
  const { actions } = useApp();
  return (
    <Modal
      title="删除任务"
      onClose={onClose}
      width={420}
      footer={<>
        <button className="btn btn-quiet" onClick={onClose}>取消</button>
        <button
          className="btn btn-danger"
          onClick={() => { void actions.deleteSession(sessionId); onClose(); }}
        >
          <Icon name="trash" size={13} />删除
        </button>
      </>}
    >
      <p className="modal-text">「{title}」的对话、执行记录与产物都会从本地移除，此操作不可撤销。</p>
    </Modal>
  );
}

function HelpDialog({ onClose }: { onClose: () => void }) {
  const { state } = useApp();
  return (
    <Modal
      title="使用说明"
      subtitle="本地优先的文档作业台"
      onClose={onClose}
      width={520}
      footer={<button className="btn btn-solid" onClick={onClose}>知道了</button>}
    >
      <div className="help">
        <section>
          <h3>它做什么</h3>
          <p>把一件事说清楚，它负责拆解步骤、调用受控工具、逐项验证，最后交付可直接使用的文件；原件只读，改动写入新副本。</p>
        </section>
        <section>
          <h3>运行方式</h3>
          <p>
            {state.connection === 'connected'
              ? '已连上本机后端（/api/v1）：上传、任务执行、预览与下载都由本地服务处理，文件不出本机。'
              : '暂时连不上本机后端，请确认后端服务已启动（默认 http://127.0.0.1:8000）。'}
          </p>
        </section>
        <section>
          <h3>快捷键</h3>
          <p className="mono" style={{ fontSize: 12.5 }}>Enter 发送 · Shift + Enter 换行 · Esc 关闭弹层</p>
        </section>
      </div>
    </Modal>
  );
}
