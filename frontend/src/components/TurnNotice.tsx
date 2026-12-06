import { useState } from 'react';
import { Icon } from './Icon';
import type { Job, Message } from '../types';

/**
 * 失败 / 警告时只提供「技术细节」折叠入口。
 * 给用户的解释由模型在正文里写，这里不再叠加任何预设话术。
 */
function detailsOf(jobs: Job[]): string[] {
  const rows: string[] = [];
  for (const job of jobs) {
    const state = job.status;
    if (state !== 'failed' && state !== 'blocked' && state !== 'warning') continue;
    const issue =
      job.blocked_reason ??
      job.validations.find((item) => item.status !== 'passed')?.summary ??
      '';
    const label = state === 'warning' ? '提示' : '未完成';
    rows.push(issue ? `${job.goal} · ${label}：${issue}` : `${job.goal} · ${label}`);
  }
  return rows;
}

export function TurnNotice({ message }: { message: Message }) {
  const [open, setOpen] = useState(false);
  const details = detailsOf(message.jobs ?? []);
  if (details.length === 0) return null;

  return (
    <div className="notice notice--tech">
      <button
        type="button"
        className="notice__toggle"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <Icon name="shield" size={12} />
        技术细节
        <span className="count">{details.length}</span>
        <Icon
          name="chevron-down"
          size={11}
          style={{ transform: open ? 'rotate(180deg)' : 'none', transition: 'transform .15s' }}
        />
      </button>
      {open && (
        <ul className="notice-details">
          {details.map((line, index) => (
            <li key={`${index}-${line.slice(0, 8)}`}>{line}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
