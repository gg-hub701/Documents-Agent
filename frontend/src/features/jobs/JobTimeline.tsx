import {
  JobDagTimelineView,
  type JobDagTimelineProps,
} from './JobDagTimeline';

export type JobTimelineProps = Omit<
  JobDagTimelineProps,
  'events' | 'taskId'
>;

/** Backward-compatible T23 entry point; T65 callers use JobDagTimeline directly. */
export function JobTimeline(props: JobTimelineProps) {
  return <JobDagTimelineView {...props} events={[]} />;
}
