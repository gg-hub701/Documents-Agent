import { useState } from 'react';
import { Icon } from './Icon';
import type { Job } from '../types';
import { JOB_TYPE_LABEL, formatDuration } from '../lib/format';
import { jobDuration } from '../lib/ui';

const NODE: Record<string, string> = {
  planned: 'step-node',
  waiting_dependency: 'step-node',
  succeeded: 'step-node done',
  warning: 'step-node warn',
  failed: 'step-node err',
  blocked: 'step-node err',
  interrupted: 'step-node err',
  running: 'step-node live',
  analyzing: 'step-node live',
  profiling_template: 'step-node live',
  converting: 'step-node live',
  generating: 'step-node live',
  modifying: 'step-node live',
  validating: 'step-node live',
  repairing: 'step-node live',
};

const STATE: Record<string, { text: string; cls: string }> = {
  planned: { text: '等待执行', cls: 'step-state' },
  waiting_dependency: { text: '等待前置', cls: 'step-state' },
  running: { text: '进行中', cls: 'step-state live' },
  analyzing: { text: '分析中', cls: 'step-state live' },
  profiling_template: { text: '分析模板', cls: 'step-state live' },
  converting: { text: '转换中', cls: 'step-state live' },
  generating: { text: '生成中', cls: 'step-state live' },
  modifying: { text: '修改中', cls: 'step-state live' },
  validating: { text: '验证中', cls: 'step-state live' },
  repairing: { text: '修复中', cls: 'step-state live' },
  warning: { text: '需确认', cls: 'step-state warn' },
  failed: { text: '未完成', cls: 'step-state err' },
  blocked: { text: '等待前置', cls: 'step-state err' },
  interrupted: { text: '已中断', cls: 'step-state err' },
};

const DONE = new Set(['succeeded', 'warning', 'failed', 'blocked', 'interrupted']);

export function RunCard({ jobs, title }: { jobs: Job[]; title?: string }) {
  const [openId, setOpenId] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  if (!jobs.length) return null;

  const done = jobs.filter((j) => DONE.has(j.status)).length;
  const finished = done === jobs.length;
  const failed = jobs.some(
    (j) =>
      j.status === 'failed'
      || j.status === 'blocked'
      || j.status === 'interrupted',
  );

  return (
    <section className={`run ${expanded ? 'run--open' : ''}`} aria-label="执行过程">
      <button
        type="button"
        className="run-head"
        aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}
      >
        <span className={finished ? (failed ? 'dot dot-danger' : 'dot dot-success') : 'dot dot-live'} />
        <span className="title">{title || '执行过程'}</span>
        <span className="meta">{finished ? `${jobs.length} 步已完成` : `${done} / ${jobs.length} 步`}</span>
        <span className="run-toggle">{expanded ? '收起' : '展开'}</span>
      </button>

      {!expanded && (
        <p className="run-brief">
          {Array.from(
            new Set(jobs.map((job) => job.goal || JOB_TYPE_LABEL[job.job_type])),
          ).join(' · ')}
        </p>
      )}

      <ol className="steps" hidden={!expanded}>
        {jobs.map((job, i) => {
          const state = STATE[job.status];
          const open = openId === job.job_id;
          const ms = jobDuration(job);
          const hasDetail = job.tools.length > 0 || job.validations.length > 0 || Boolean(job.blocked_reason);
          return (
            <li className={`step ${job.status}`} key={job.job_id}>
              <span className="step-rail">
                <span className={NODE[job.status] ?? 'step-node'}>
                  {job.status === 'succeeded' ? <Icon name="check" size={9} stroke={3} />
                    : job.status === 'warning' || job.status === 'failed' || job.status === 'blocked' ? '!'
                      : i + 1}
                </span>
              </span>
              <div className="step-body">
                <div className="step-line">
                  <span className="step-title">{job.goal || JOB_TYPE_LABEL[job.job_type]}</span>
                  {state && <span className={state.cls}>{state.text}</span>}
                </div>
                <div className="step-meta">
                  {job.target_format && <span>{String(job.target_format).toUpperCase()}</span>}
                  {ms > 0 && <><span className="sep">·</span><span>{formatDuration(ms)}</span></>}
                  {job.validations.length > 0 && (
                    <><span className="sep">·</span><span>{job.validations.filter((v) => v.status === 'passed').length}/{job.validations.length} 项检查通过</span></>
                  )}
                  {hasDetail && (
                    <button className="step-more" onClick={() => setOpenId(open ? null : job.job_id)} aria-expanded={open}>
                      {open ? '收起' : '展开'}
                    </button>
                  )}
                </div>
                {open && hasDetail && (
                  <div className="step-detail">
                    {job.tools.length > 0 && (
                      <>
                        {job.tools.map((t) => (
                          <div className={`detail-row ${t.status === 'failed' ? 'err' : t.status === 'warning' ? 'warn' : 'ok'}`} key={t.id}>
                            <Icon name={t.status === 'failed' ? 'close' : t.status === 'warning' ? 'alert' : 'check'} size={10} />
                            <span>{t.label || t.tool_name}</span>
                            <span className="tool">{t.detail ?? t.tool_name}</span>
                            {t.duration_ms != null && <span className="ms">{formatDuration(t.duration_ms)}</span>}
                          </div>
                        ))}
                      </>
                    )}
                    {job.validations.length > 0 && (
                      <>
                        {job.validations.map((v) => (
                          <div className={`detail-row ${v.status === 'failed' ? 'err' : v.status === 'warning' ? 'warn' : 'ok'}`} key={v.id}>
                            <Icon name={v.status === 'failed' ? 'close' : v.status === 'warning' ? 'alert' : 'check'} size={10} />
                            <span>{v.label}</span>
                            {v.summary && <span className="ms" style={{ marginLeft: 'auto' }}>{v.summary}</span>}
                          </div>
                        ))}
                      </>
                    )}
                  </div>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
