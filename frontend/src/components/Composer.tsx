import { useEffect, useRef, useState } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { ROLE_LABEL } from '../lib/format';
import { badgeOf, kindOf, useDismiss } from '../lib/ui';
import {
  continuationBaseOptions,
  resolveContinuationBase,
} from '../services/backend/continuation';

const ROLES = ['source_file', 'conversion_input', 'template', 'data_source', 'reference_image'] as const;

export function Composer() {
  const { state, active, actions } = useApp();
  const [focused, setFocused] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [roleFor, setRoleFor] = useState<string | null>(null);
  const [baseFor, setBaseFor] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const textRef = useRef<HTMLTextAreaElement>(null);
  const chipsRef = useDismiss(roleFor !== null, () => setRoleFor(null));
  const baseMenuRef = useDismiss(baseFor, () => setBaseFor(false));

  // 已有对话轮次后不再展示历史附件，避免把上一轮的输入误当成待发送附件
  const uploads = active && active.messages.length === 0 ? active.uploads : [];
  const draft = state.draft;
  const continuationOptions = active && active.messages.length > 0
    ? continuationBaseOptions(active)
    : [];
  const continuationBase = active
    ? resolveContinuationBase(
        active,
        state.continuationBase,
        state.selectedArtifactId,
      )
    : null;
  const selectedContinuation = continuationOptions.find(
    (option) =>
      option.ref.kind === continuationBase?.kind &&
      option.ref.id === continuationBase?.id,
  );
  const selectedFormat = selectedContinuation?.format ?? continuationOptions[0]?.format;
  const waiting =
    active?.messages.some((message) => message.clarification?.status === 'pending') ?? false;

  useEffect(() => {
    const el = textRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [draft]);

  const submit = () => {
    if (state.streaming || !draft.trim()) return;
    void actions.sendMessage(draft);
  };

  const addFiles = (files: File[]) => { if (files.length) void actions.uploadFiles(files); };

  return (
    <div
      className="composer-dock"
      onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false); }}
      onDrop={(e) => { e.preventDefault(); setDragging(false); addFiles(Array.from(e.dataTransfer.files ?? [])); }}
    >
      <div className={`composer ${focused ? 'focused' : ''} ${dragging ? 'dragging' : ''}`}>
        {continuationOptions.length > 0 && (
          <div className="composer-attach" ref={baseMenuRef}>
            <div style={{ position: 'relative' }}>
              <div className="chip">
                <span className={`file-kind ${kindOf(selectedFormat)}`}>
                  {badgeOf(selectedFormat)}
                </span>
                <button
                  className="name"
                  onClick={() => setBaseFor((value) => !value)}
                  title="选择后续处理基准"
                >
                  基于：{selectedContinuation?.label ?? continuationOptions[0].label}
                </button>
              </div>
              {baseFor && (
                <div className="menu composer-base-menu">
                  <div className="menu-label">处理基准</div>
                  {continuationOptions.map((option) => (
                    <button
                      key={`${option.ref.kind}:${option.ref.id}`}
                      className="menu-item"
                      onClick={() => {
                        actions.setContinuationBase(option.ref);
                        setBaseFor(false);
                      }}
                    >
                    <span className={`file-kind ${kindOf(option.format)}`}>
                      {badgeOf(option.format)}
                    </span>
                      {option.ref.kind === 'artifact' ? '结果' : '原件'}：{option.label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}

        {uploads.length > 0 && (
          <div className="composer-attach" ref={chipsRef}>
            {uploads.map((u) => (
              <div key={u.upload_id} style={{ position: 'relative' }}>
                <div className={`chip ${u.status === 'failed' ? 'failed' : ''}`}>
                  <span style={{ color: 'var(--faint)', display: 'flex' }}><Icon name="file" size={12} /></span>
                  <button className="name" onClick={() => setRoleFor(roleFor === u.upload_id ? null : u.upload_id)} title="指定文件角色">
                    {u.original_name}
                  </button>
                  {u.status === 'uploading' || u.status === 'validating' ? (
                    <span className="state">预检中</span>
                  ) : u.status === 'failed' ? (
                    <span className="state" title={u.error}>失败</span>
                  ) : u.role && u.role !== 'source_file' ? (
                    <span className="state">{u.role ? ROLE_LABEL[u.role] : ''}</span>
                  ) : null}
                  <button className="x" onClick={() => actions.removeUpload(u.upload_id)} title="移除" aria-label="移除文件">
                    <Icon name="close" size={11} />
                  </button>
                </div>
                {roleFor === u.upload_id && (
                  <div className="menu" style={{ top: 'calc(100% + 6px)', left: 0, minWidth: 168 }}>
                    <div className="menu-label">文件角色</div>
                    {ROLES.map((r) => (
                      <button
                        key={r}
                        className="menu-item"
                        onClick={() => { actions.setUploadRole(u.upload_id, r); setRoleFor(null); }}
                      >
                        <span className={u.role === r ? 'dot dot-accent' : 'dot'} />
                        {ROLE_LABEL[r]}
                        {u.role === r && <Icon name="check" size={12} style={{ marginLeft: 'auto' }} />}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        <textarea
          ref={textRef}
          value={draft}
          rows={1}
          maxLength={8000}
          aria-label="任务指令"
          placeholder={
            waiting
              ? '在上面的卡片里补充信息后继续…'
              : state.streaming
                ? '正在执行，可随时停止…'
              : (active?.messages.length ?? 0) > 0
                ? '接着说要改哪里，或追加一份新结果…'
                : '说清你要的结果，或把文件拖进来…'
          }
          onChange={(e) => actions.setUi({ draft: e.target.value })}
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
          onPaste={(e) => {
            const files = Array.from(e.clipboardData.files ?? []);
            if (files.length) { e.preventDefault(); addFiles(files); }
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); }
          }}
        />

        <div className="composer-bar">
          <button className="icon-btn" onClick={() => fileRef.current?.click()} title="添加文件" aria-label="添加文件">
            <Icon name="paperclip" size={17} />
          </button>
          <span className="composer-hint">
            {dragging ? '松开以添加文件' : draft.length > 0 ? `${draft.length} / 8000` : 'Enter 发送 · Shift 换行'}
          </span>
          {state.streaming && !waiting ? (
            <button className="send stopping" onClick={actions.stopGeneration} title="停止生成" aria-label="停止生成">
              <Icon name="stop" size={13} solid />
            </button>
          ) : (
            <button className="send" onClick={submit} disabled={!draft.trim()} title="发送" aria-label="发送">
              <Icon name="send" size={17} />
            </button>
          )}
        </div>

        <input
          ref={fileRef} type="file" multiple hidden
          accept=".docx,.xlsx,.pptx,.pdf,.csv,.md,.txt,.png,.jpg,.jpeg,.webp"
          onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = ''; }}
        />
      </div>

      {uploads.length > 0 && (
        <div className="composer-note">
          <Icon name="lock" size={11} />
          <span>原件只读，改动写入新副本；点文件名可指定它的角色</span>
        </div>
      )}
    </div>
  );
}





