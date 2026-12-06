import { useMemo, useState } from 'react';
import { Icon } from './Icon';
import type { Job, Message } from '../types';

type Tone = 'failure' | 'warning' | 'empty';

interface Outcome {
  tone: Tone;
  failed: Job[];
  warned: Job[];
  blocked: Job[];
  details: string[];
}

function codesOf(job: Job): string[] {
  const codes: string[] = [];
  for (const check of job.validations ?? []) {
    if (check.status !== 'passed' && check.validator) {
      codes.push(check.validator);
    }
  }
  return codes;
}

function outcomeOf(
  jobs: Job[],
  hasContent: boolean,
  hasArtifacts: boolean,
  running: boolean,
  isLast: boolean,
): Outcome | null {
  const failed = jobs.filter((job) => job.status === 'failed');
  const blocked = jobs.filter((job) => job.status === 'blocked');
  const warned = jobs.filter((job) => job.status === 'warning');

  const details: string[] = [];
  for (const job of jobs) {
    const label = job.goal || job.job_type;
    if (job.status === 'failed') {
      details.push(
        `${label} · 未完成${job.blocked_reason ? `：${job.blocked_reason}` : ''}${
          codesOf(job).length ? `（${codesOf(job).join('、')}）` : ''
        }`,
      );
    } else if (job.status === 'warning') {
      details.push(
        `${label} · 已生成，但有一条提示${
          codesOf(job).length ? `（${codesOf(job).join('、')}）` : ''
        }`,
      );
    } else if (job.status === 'blocked') {
      details.push(`${label} · 等待前置结果${job.blocked_reason ? `：${job.blocked_reason}` : ''}`);
    }
  }

  if (failed.length > 0 || blocked.length > 0) {
    return { tone: 'failure', failed, warned, blocked, details };
  }
  if (warned.length > 0) {
    return { tone: 'warning', failed, warned, blocked, details };
  }
  if (isLast && !running && !hasContent && !hasArtifacts && jobs.length === 0) {
    return { tone: 'empty', failed, warned, blocked, details };
  }
  return null;
}

const COPY: Record<Tone, { title: string; body: string }> = {
  failure: {
    title: '这次没有生成回答',
    body: '原始文件没有被改动。可以展开技术细节查看原因，或换一种说法再试一次。',
  },
  warning: {
    title: '结果已经生成',
    body: '有一处需要在交付前确认。可以展开技术细节查看，或把要求补充得更具体后重新生成。',
  },
  empty: {
    title: '这次没有拿到回答',
    body: '模型没有返回内容。可以再发一次，或把要求说得更具体一些。',
  },
};

export function TurnNotice({
  message,
  running,
  isLast = false,
}: {
  message: Message;
  running: boolean;
  isLast?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const hasContent = Boolean(message.content && message.content.trim());
  const hasArtifacts = Boolean(message.artifacts && message.artifacts.length > 0);
  const outcome = useMemo(
    () => outcomeOf(message.jobs ?? [], hasContent, hasArtifacts, running, isLast),
    [message.jobs, hasContent, hasArtifacts, running, isLast],
  );

  if (!outcome) return null;

  const { title, body } = COPY[outcome.tone];
  const hasDetails = outcome.details.length > 0;

  return (
    <section className={`notice notice--${outcome.tone}`} aria-live="polite">
      <div className="notice__head">
        <span className="notice__mark" aria-hidden="true">
          <Icon name={outcome.tone === 'failure' ? 'shield' : 'info'} size={13} />
        </span>
        <h3 className="notice__title">{title}</h3>
      </div>
      <p className="notice__body">{body}</p>

      {hasDetails && (
        <>
          <button
            type="button"
            className="notice__toggle"
            aria-expanded={open}
            onClick={() => setOpen((value) => !value)}
          >
            {open ? '收起技术细节' : '展开技术细节'}
            <span className="notice__chevron" aria-hidden="true">{open ? '▴' : '▾'}</span>
          </button>
          {open && (
            <ul className="notice__details">
              {outcome.details.map((line, index) => (
                <li key={index}>{line}</li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
