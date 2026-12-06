import type { Job, UploadRecord } from '../types';

interface JobInputRef {
  kind: string;
  role?: string;
  id?: string;
  ref_id?: string;
}

export interface JobLineage {
  uploads: UploadRecord[];
  jobs: Job[];
}

function refIdOf(ref: JobInputRef): string {
  return String(ref.ref_id ?? ref.id ?? '');
}

export function buildJobLineage(
  job: Job | undefined,
  jobs: Job[],
  uploads: UploadRecord[],
): JobLineage {
  if (!job) return { uploads: [], jobs: [] };

  const jobsById = new Map(jobs.map((item) => [item.job_id, item]));
  const jobsByArtifact = new Map<string, Job>();
  for (const item of jobs) {
    if (item.result_artifact_id) {
      jobsByArtifact.set(item.result_artifact_id, item);
    }
    for (const artifactId of item.result_artifact_ids ?? []) {
      jobsByArtifact.set(artifactId, item);
    }
  }

  const visitedJobs = new Set<string>();
  const visitedUploads = new Set<string>();
  const orderedJobs: Job[] = [];
  const orderedUploads: UploadRecord[] = [];

  const addUpload = (refId: string) => {
    const upload = uploads.find(
      (item) => item.file_id === refId || item.upload_id === refId,
    );
    if (!upload || visitedUploads.has(upload.upload_id)) return;
    visitedUploads.add(upload.upload_id);
    orderedUploads.push(upload);
  };

  const visit = (current: Job) => {
    if (visitedJobs.has(current.job_id)) return;
    visitedJobs.add(current.job_id);

    for (const ref of current.input_refs ?? []) {
      const refId = refIdOf(ref);
      if (ref.kind === 'upload' || ref.kind === 'uploaded_file') {
        addUpload(refId);
        continue;
      }
      if (ref.kind !== 'artifact') continue;
      const producer = jobsByArtifact.get(refId);
      if (producer) visit(producer);
    }

    for (const dependencyId of current.depends_on ?? []) {
      const dependency = jobsById.get(dependencyId);
      if (dependency) visit(dependency);
    }

    orderedJobs.push(current);
  };

  visit(job);
  return { uploads: orderedUploads, jobs: orderedJobs };
}
