import { Icon } from './Icon';
import { badgeOf, kindOf } from '../lib/ui';
import { buildJobLineage } from '../lib/lineage';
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

export function LineageChain({ artifact, job, jobs, uploads }: Props) {
  const steps: Step[] = [];
  const lineage = buildJobLineage(job, jobs, uploads);

  for (const upload of lineage.uploads) {
    steps.push({
      key: `upload-${upload.upload_id}`,
      kind: 'upload',
      title: upload.original_name,
      meta: '上传原件 · 只读',
      format: String(upload.format),
    });
  }

  for (const lineageJob of lineage.jobs) {
    steps.push({
      key: `job-${lineageJob.job_id}`,
      kind: 'job',
      title: lineageJob.goal,
      meta: lineageJob.job_id === job?.job_id ? `本步执行 · ${lineageJob.status}` : '前置步骤',
      format: lineageJob.target_format ? String(lineageJob.target_format) : undefined,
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
