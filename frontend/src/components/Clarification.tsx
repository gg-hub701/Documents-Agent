import { useState } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import type { Clarification as ClarificationData } from '../types';

export function Clarification({ data }: { data: ClarificationData }) {
  const { actions } = useApp();
  const [free, setFree] = useState('');
  const [busy, setBusy] = useState(false);

  if (data.status !== 'pending') {
    return (
      <div className="clarify-opt" style={{ cursor: 'default', borderStyle: 'dashed' }}>
        <Icon
          name={data.status === 'answered' ? 'check' : 'close'}
          size={13}
          style={{ marginTop: 2, color: 'var(--faint)' }}
        />
        <span className="faint" style={{ fontSize: 12 }}>
          {data.status === 'answered' ? '已补充信息，继续执行' : '本轮已取消'}
        </span>
      </div>
    );
  }

  const answer = (value: string) => {
    const trimmed = value.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    void actions.answerClarification(trimmed).finally(() => setBusy(false));
  };

  return (
    <div className="clarify" aria-busy={busy}>
      <div className="clarify-head">
        <span className="clarify-head__mark" aria-hidden="true">
          <Icon name="info" size={12} />
        </span>
        <span>需要你补充一点信息，回答后会在同一轮继续</span>
      </div>

      <div className="clarify-q">{data.question}</div>

      <div className="clarify-opts">
        {data.suggested_answers.map((opt) => (
          <button
            className="clarify-opt"
            key={opt.value}
            onClick={() => answer(opt.value)}
            disabled={busy}
          >
            <span className="radio" />
            <span className="clarify-opt-main">
              <span className="clarify-opt-label">
                {opt.label}
                {opt.recommended && <span className="rec">建议</span>}
              </span>
              {opt.rationale && <span className="clarify-opt-why">{opt.rationale}</span>}
            </span>
          </button>
        ))}
      </div>

      <div className="clarify-free">
        <input
          value={free}
          onChange={(e) => setFree(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing) answer(free);
          }}
          placeholder="或者直接写下你的答案"
          aria-label="自定义答案"
          disabled={busy}
        />
        <button className="btn btn-sm" disabled={busy || !free.trim()} onClick={() => answer(free)}>
          {busy ? '提交中…' : '提交'}
        </button>
      </div>

      <div className="clarify-foot">
        <span className="text">已完成的步骤不会重跑，取消也不会改动任何文件</span>
        <span className="spacer" />
        <button className="link-btn" onClick={actions.cancelClarification} disabled={busy}>
          取消本轮
        </button>
      </div>
    </div>
  );
}
