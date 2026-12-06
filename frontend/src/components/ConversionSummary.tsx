import { Icon } from './Icon';
import { formatBytes } from '../lib/format';
import { badgeOf, kindOf } from '../lib/ui';
import type { PreviewManifestDto } from '../api/client';
import type { Artifact, Job, UploadRecord } from '../types';

import { friendlyWarning } from '../lib/warnings';

interface Props {
  artifact: Artifact;
  job?: Job;
  uploads: UploadRecord[];
  manifest: PreviewManifestDto | null;
}

interface SourceFile {
  name: string;
  format: string;
}

function refIdOf(ref: { id?: string; ref_id?: string }): string {
  return String(ref.ref_id ?? ref.id ?? '');
}

function sourceFiles(job: Job | undefined, uploads: UploadRecord[]): SourceFile[] {
  if (!job) return [];
  const files: SourceFile[] = [];
  for (const ref of job.input_refs ?? []) {
    if (ref.kind !== 'upload' && ref.kind !== 'uploaded_file') continue;
    const refId = refIdOf(ref);
    const upload = uploads.find(
      (item) => item.file_id === refId || item.upload_id === refId,
    );
    const format = String(upload?.format ?? '').toUpperCase();
    const name = upload?.original_name ?? (format ? `${format} 源文件` : '来源文件');
    if (!files.some((item) => item.name === name)) {
      files.push({ name, format: format || 'FILE' });
    }
  }
  return files;
}

function scaleOf(manifest: PreviewManifestDto | null): string | null {
  if (!manifest) return null;
  if (manifest.kind === 'pages' && manifest.page_count) return `${manifest.page_count} 页`;
  if (manifest.kind === 'table' && manifest.table) return `${manifest.table.total_rows} 行`;
  if (manifest.kind === 'text' && manifest.text_blocks.length > 0) {
    return `${manifest.text_blocks.length} 段`;
  }
  return null;
}

/** 只展示人能读懂的提示，像 DOCX_UNSUPPORTED_OBJECT 这样的机器码不抛给用户。 */
function isMachineCode(value: string): boolean {
  return /^[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*$/.test(value.trim());
}

export function ConversionSummary({ artifact, job, uploads, manifest }: Props) {
  const sources = sourceFiles(job, uploads);
  const target = String(artifact.format).toUpperCase();
  const scale = scaleOf(manifest);
  const warnings = [
    ...(artifact.warning ? [artifact.warning] : []),
    ...((job?.warnings ?? []).filter((item) => item !== artifact.warning)),
  ]
    .filter((item) => !isMachineCode(item))
    .slice(0, 3);

  return (
    <section className="convert" aria-label="转换摘要">
      <div className="convert__head">
        <span className="convert__label">转换摘要</span>
        {scale && <span className="convert__scale">{scale}</span>}
      </div>

      <div className="convert__flow">
        {sources.length > 0 ? (
          sources.map((source, index) => (
            <span className="convert__side" key={`${source.name}-${index}`}>
              <span className={`file-kind ${kindOf(source.format)}`}>{badgeOf(source.format)}</span>
              <span className="convert__fmt">{source.name}</span>
            </span>
          ))
        ) : (
          <span className="convert__side">
            <span className="convert__fmt faint">
              {job?.job_type === 'generate_from_scratch' ? '从零生成' : '来源文件'}
            </span>
          </span>
        )}

        <span className="convert__arrow" aria-hidden="true">
          <Icon name="arrow-right" size={13} />
        </span>

        <span className="convert__side convert__side--target">
          <span className={`file-kind ${kindOf(target)}`}>{badgeOf(target)}</span>
          <span className="convert__fmt">{target}</span>
        </span>
      </div>

      <div className="convert__facts">
        <span>{job?.goal || artifact.label}</span>
        <span className="convert__dot">·</span>
        <span>{formatBytes(artifact.size_bytes)}</span>
        <span className="convert__dot">·</span>
        <span className="mono">{String(artifact.sha256).slice(0, 8)}</span>
      </div>

      {warnings.length > 0 && (
        <ul className="convert__warnings">
          {warnings.map((warning, index) => (
            <li key={index}>
              <Icon name="alert" size={12} style={{ marginTop: 2 }} />
              <span>{friendlyWarning(warning)}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
