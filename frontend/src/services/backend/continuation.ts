import type { BaseRef } from '../../api/client';
import { isDeliverableArtifact } from '../../lib/artifacts';
import type { Session } from '../../types';

export interface ContinuationBaseOption {
  ref: BaseRef;
  label: string;
  format: string;
}

export function continuationBaseOptions(session: Session): ContinuationBaseOption[] {
  const artifacts = session.artifacts
    .filter(isDeliverableArtifact)
    .map((artifact) => ({
      ref: { kind: 'artifact', id: artifact.artifact_id } as BaseRef,
      label: artifact.label,
      format: artifact.format,
    }));
  const uploads = session.uploads
    .filter((item) => item.status === 'validated' && item.file_id)
    .map((item) => ({
      ref: { kind: 'uploaded_file', id: item.file_id! } as BaseRef,
      label: item.original_name,
      format: item.format,
    }));
  return [...artifacts.reverse(), ...uploads];
}

export function defaultContinuationBase(session: Session): BaseRef | null {
  const artifacts = session.artifacts.filter(isDeliverableArtifact);
  if (artifacts.length > 0) {
    return { kind: 'artifact', id: artifacts[artifacts.length - 1].artifact_id };
  }
  const upload = session.uploads.find(
    (item) => item.status === 'validated' && item.file_id,
  );
  return upload ? { kind: 'uploaded_file', id: upload.file_id! } : null;
}

export function resolveContinuationBase(
  session: Session,
  requested: BaseRef | null,
  selectedArtifactId?: string | null,
): BaseRef | null {
  const options = continuationBaseOptions(session);
  const candidates = [
    requested,
    selectedArtifactId ? ({ kind: 'artifact', id: selectedArtifactId } as BaseRef) : null,
  ].filter(Boolean) as BaseRef[];

  for (const candidate of candidates) {
    const matches = options.some(
      (option) => option.ref.kind === candidate.kind && option.ref.id === candidate.id,
    );
    if (matches) {
      return candidate;
    }
  }
  return defaultContinuationBase(session);
}
