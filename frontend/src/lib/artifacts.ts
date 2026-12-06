import type { Artifact } from '../types';

const DELIVERABLE_KINDS = new Set<Artifact['kind']>([
  'result',
  'export',
  'intermediate',
]);

export function isDeliverableArtifact(
  artifact: Pick<Artifact, 'kind' | 'state'>,
): boolean {
  return artifact.state === 'published' && DELIVERABLE_KINDS.has(artifact.kind);
}
