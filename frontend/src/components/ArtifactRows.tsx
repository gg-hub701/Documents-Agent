import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { formatBytes } from '../lib/format';
import { badgeOf, kindOf } from '../lib/ui';
import { downloadArtifactFile } from '../lib/export';
import { isDeliverableArtifact } from '../lib/artifacts';
import type { Artifact } from '../types';

const MACHINE_CODE = /^[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*$/;

/** 机器码（如 DOCX_UNSUPPORTED_OBJECT）不直接展示给用户。 */
function friendlyWarning(value: string): string {
  return MACHINE_CODE.test(value.trim()) ? "文档里有部分内容暂不支持处理" : value;
}

export function ArtifactRows({ artifacts }: { artifacts: Artifact[] }) {
  const { state, actions } = useApp();
  const deliverables = artifacts.filter(isDeliverableArtifact);
  if (!deliverables.length) return null;

  const open = (a: Artifact) => actions.setUi({
    rightOpen: true, selectedArtifactId: a.artifact_id, viewSource: 'result', previewPage: 1,
  });

  const download = (a: Artifact) => {
    const name = downloadArtifactFile(a);
    actions.toast(name ? `已开始下载 ${name}` : '该产物暂无可下载内容', name ? 'success' : 'info');
  };

  return (
    <div className="delivery">
      {deliverables.map((a) => {
        const selected = state.rightOpen && state.selectedArtifactId === a.artifact_id;
        return (
          <div
            className="file-row"
            key={a.artifact_id}
            style={selected ? { background: 'rgba(255, 254, 251, .9)' } : undefined}
          >
            <button className="file-main" onClick={() => open(a)} title={`预览 ${a.label}`}>
              <span className={`file-kind ${kindOf(a.format)}`}>{badgeOf(a.format)}</span>
              <span className="file-name">{a.label}</span>
              {a.warning && <span className="file-flag" title={friendlyWarning(a.warning)}>!</span>}
              <span className="file-meta">
                {String(a.format).toUpperCase()} · {formatBytes(a.size_bytes)}
                {a.kind !== 'result' && a.kind !== 'export' && ' · 中间件'}
              </span>
            </button>
            <span className="file-actions">
              <button className="icon-btn" onClick={() => download(a)} title="下载" aria-label="下载">
                <Icon name="download" size={15} />
              </button>
            </span>
          </div>
        );
      })}
    </div>
  );
}
