import { useEffect, useRef } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { RunCard } from './RunCard';
import { ArtifactRows } from './ArtifactRows';
import { Clarification } from './Clarification';
import { TurnNotice } from './TurnNotice';
import { Composer } from './Composer';
import { renderMarkdown } from '../lib/markdown';
import { formatBytes, formatTime } from '../lib/format';
import { isDeliverableArtifact } from '../lib/artifacts';
import { badgeOf, kindOf } from '../lib/ui';
import type { Message } from '../types';

const PROMPTS = [
  '生成季度经营分析报告',
  '清洗订单表并汇总金额',
  'Word 合同转成 PDF',
  '批量生成 10 份合同',
];

export function Chat() {
  const { state, active, actions } = useApp();
  const threadRef = useRef<HTMLDivElement>(null);
  const messages = active?.messages ?? [];

  useEffect(() => {
    const el = threadRef.current;
    if (!el) return;
    el.scrollTo({ top: el.scrollHeight, behavior: state.streaming ? 'smooth' : 'auto' });
  }, [messages.length, state.streaming, messages[messages.length - 1]?.content]);

  return (
    <main className="chat">
      <div className="thread" ref={threadRef}>
<div className={`thread-inner ${messages.length === 0 ? 'centered' : ''}`}>
          {messages.length === 0 ? (
            <Welcome onPick={(t) => { actions.setUi({ draft: t }); }} />
          ) : (
            messages.map((m, i) => (
              <Turn key={i} message={m} last={i === messages.length - 1} />
            ))
          )}
        </div>
      </div>
      <Composer />
    </main>
  );
}

function Welcome({ onPick }: { onPick: (text: string) => void }) {
  return (
    <section className="welcome">
      <div className="kicker">本地文档智能体</div>
      <h1>让每一份文档，<br />都抵达交付标准。</h1>
      <p>
        上传 Word、Excel、PPT、PDF 或图片，一句话说明目标。<br />拆解、执行与验证都在本地完成，交付前由你验收。
      </p>
      <div className="prompts">
        {PROMPTS.map((p) => (
          <button key={p} className="prompt" onClick={() => onPick(p)}>
            <span>{p}</span>
            <Icon name="arrow-up-right" size={14} className="prompt-arrow" />
          </button>
        ))}
      </div>
      <div className="welcome-foot">
        本地运行 · 原件只读 · 改动另存为新副本 · 验证通过方可交付
      </div>
    </section>
  );
}

function Turn({ message, last }: { message: Message; last: boolean }) {
  const { state, active, actions } = useApp();
  const isUser = message.role === 'user';
  const running = message.streaming || (state.streaming && last && !isUser);
  const deliverables = (message.artifacts ?? []).filter(isDeliverableArtifact);
  const hasArtifacts = deliverables.length > 0;
  const hasFailedJob = (message.jobs ?? []).some((job) =>
    job.status === 'failed' || job.status === 'blocked' || job.status === 'interrupted',
  );

  if (isUser) {
    const attachments = message.attachments ?? [];
    const openUpload = (fileId: string) =>
      actions.setUi({ rightOpen: true, previewUploadId: fileId, selectedArtifactId: null });
    return (
      <article className="turn user">
        {message.content ? <div className="user-bubble">{message.content}</div> : null}
        {attachments.length > 0 && (
          <div className="user-files">
            {attachments.map((file) => (
              <button
                key={file.upload_id}
                className="user-file"
                onClick={() => openUpload(file.file_id ?? file.upload_id)}
                title="在右栏打开原件"
              >
                <span className={`file-kind ${kindOf(file.format)}`}>
                  {badgeOf(file.format)}
                </span>
                <span className="ellipsis">{file.original_name}</span>
                <span className="user-file__size">{formatBytes(file.size_bytes)}</span>
              </button>
            ))}
          </div>
        )}
        <div className="turn-time">{formatTime(message.created_at)}</div>
      </article>
    );
  }

  const copy = () => {
    void navigator.clipboard?.writeText(message.content).then(
      () => actions.toast('已复制到剪贴板', 'success'),
      () => actions.toast('复制失败', 'error'),
    );
  };

  return (
    <article className={`turn ${running ? 'running' : ''}`}>
      {(message.jobs?.length ?? 0) > 0 && <RunCard jobs={message.jobs ?? []} title={message.plan?.goal} />}

      {message.content && (
        <div className="run-text prose" dangerouslySetInnerHTML={{ __html: renderMarkdown(message.content) }} />
      )}

      {running && !message.content && !message.plan && !message.clarification && (
        <div className="skeleton" aria-label="正在思考">
          <span /><span /><span />
        </div>
      )}

      {active?.status === 'queued' && last && (
        <p className="run-hint">已进入执行队列，等待 worker 开始处理…</p>
      )}

      {message.clarification && <Clarification data={message.clarification} />}

      {hasArtifacts && <ArtifactRows artifacts={deliverables} />}

      {!running && !message.clarification && (
        <TurnNotice message={message} />
      )}

      {!running && (message.content || hasArtifacts || hasFailedJob) && (
        <div className="turn-actions">
          {message.content && (
            <button className="link-btn" onClick={copy}><Icon name="copy" size={12} />复制</button>
          )}
          {last && !running && (
            <button
              className="link-btn"
              onClick={() => {
                const box = document.querySelector<HTMLTextAreaElement>('.composer textarea');
                box?.focus();
                box?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
              }}
            >
              <Icon name="send" size={12} />继续处理
            </button>
          )}
          {last && <button className="link-btn" onClick={actions.regenerate}><Icon name="refresh" size={12} />重新生成</button>}
        </div>
      )}
    </article>
  );
}



