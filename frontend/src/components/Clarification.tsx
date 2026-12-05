import { useState } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import type { Clarification as ClarificationData } from '../types';

export function Clarification({ data }: { data: ClarificationData }) {
  const { actions } = useApp();
  const [free, setFree] = useState('');

  if (data.status !== 'pending') {
    return (
      <div className="clarify-opt" style={{ cursor: 'default', borderStyle: 'dashed' }}>
        <Icon name={data.status === 'answered' ? 'check' : 'close'} size={13} style={{ marginTop: 2, color: 'var(--faint)' }} />
        <span className="faint" style={{ fontSize: 12 }}>
          {data.status === 'answered' ? '已补充信息，继续执行' : '本轮已取消'}
        </span>
      </div>
    );
  }

  const answer = (value: string) => { if (value.trim()) void actions.answerClarification(value.trim()); };

  return (
    <div className="clarify">
      <div className="clarify-q">{data.question}</div>
      <div className="clarify-opts">
        {data.suggested_answers.map((opt) => (
          <button className="clarify-opt" key={opt.value} onClick={() => answer(opt.value)}>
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
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) answer(free); }}
          placeholder="或者直接写下你的答案"
          aria-label="自定义答案"
        />
        <button className="btn btn-sm" disabled={!free.trim()} onClick={() => answer(free)}>提交</button>
      </div>
      <div className="clarify-foot">
        <span className="text">回答后会在同一轮里继续，不会重复已完成步骤</span>
        <span className="spacer" />
        <button className="link-btn" onClick={actions.cancelClarification}>取消本轮</button>
      </div>
    </div>
  );
}
