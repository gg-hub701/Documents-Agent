import { Icon } from './Icon';
import { badgeOf, kindOf } from '../lib/ui';
import type { Artifact, Job, UploadRecord } from '../types';

interface Props {
  artifact: Artifact;
  job?: Job;
  jobs: Job[];
  uploads: UploadRecord[];
}

interface Step {
  key: string;
  kind: 'upload' | 'job' | 'artifact';
  title: string;
  meta?: string;
  format?: string;
}

function refIdOf(ref: { id?: string; ref_id?: string }): string {
  return String(ref.ref_id ?? ref.id ?? '');
}

export function LineageChain({ artifact, job, jobs, uploads }: Props) {
  const steps: Step[] = [];

  const refs = (job?.input_refs ?? []).filter(
    (ref) => ref.kind === 'upload' || ref.kind === 'uploaded_file',
  );
  const refIds = new Set(refs.map(refIdOf));

  for (const upload of uploads) {
    if (refIds.size > 0 && !refIds.has(upload.file_id ?? '') && !refIds.has(upload.upload_id)) {
      continue;
    }
    steps.push({
      key: `upload-${upload.upload_id}`,
      kind: 'upload',
      title: upload.original_name,
      meta: '上传原件 · 只读',
      format: String(upload.format),
    });
  }

  for (const dependencyId of job?.depends_on ?? []) {
    const dependency = jobs.find((item) => item.job_id === dependencyId);
    if (!dependency) continue;
    steps.push({
      key: `dependency-${dependency.job_id}`,
      kind: 'job',
      title: dependency.goal,
      meta: '前置步骤',
      format: dependency.target_format ? String(dependency.target_format) : undefined,
    });
  }

  if (job) {
    steps.push({
      key: `job-${job.job_id}`,
      kind: 'job',
      title: job.goal,
      meta: `本步执行 · ${job.status}`,
      format: job.target_format ? String(job.target_format) : undefined,
    });
  }

  steps.push({
    key: `artifact-${artifact.artifact_id}`,
    kind: 'artifact',
    title: artifact.label,
    meta: '交付产物',
    format: String(artifact.format),
  });

  return (
    <ol className="chain" aria-label="结果血缘">
      {steps.map((step) => (
        <li className={`chain__row chain__row--${step.kind}`} key={step.key}>
          <span className="chain__mark" aria-hidden="true">
            <Icon
              name={step.kind === 'upload' ? 'paperclip' : step.kind === 'artifact' ? 'doc' : 'check'}
              size={11}
            />
          </span>
          <span className="chain__main">
            <span className="chain__title ellipsis">{step.title}</span>
            {step.meta && <span className="chain__meta">{step.meta}</span>}
          </span>
          {step.format && (
            <span className={`file-kind ${kindOf(step.format)}`}>{badgeOf(step.format)}</span>
          )}
        </li>
      ))}
    </ol>
  );
}
