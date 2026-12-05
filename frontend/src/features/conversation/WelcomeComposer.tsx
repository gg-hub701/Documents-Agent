/**
 * 新建任务欢迎态：原型里的「一句话说明目标」输入卡。
 *
 * 与 FileDock 的区别：这里不展示逐个文件的预检细节，只保留原型里的附件芯片；
 * 上传、校验与创建任务仍复用 lib/api/client 与 uploads/validation 的真实实现。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';

import { ContractError, createTask, uploadFile } from '../../lib/api/client';
import { useShellStore } from '../../app/shellStore';
import {
  MAX_UPLOAD_COUNT,
  SUPPORTED_SUFFIXES,
  formatBytes,
  validateLocalFile,
} from '../uploads/validation';
import './welcome.css';

const ACCEPT = Object.keys(SUPPORTED_SUFFIXES).join(',');

const PROMPTS: ReadonlyArray<{ label: string; instruction: string }> = [
  {
    label: '生成季度经营分析报告',
    instruction: '把这份季度经营数据整理成一份经营分析报告，输出 DOCX 和 PDF',
  },
  {
    label: '清洗订单表并汇总金额',
    instruction: '清洗这份订单表，按部门汇总金额，输出 Excel',
  },
  {
    label: 'Word 合同转成 PDF',
    instruction: '把这份 Word 合同转成 PDF，并逐页检查版式',
  },
  {
    label: '批量生成 10 份合同',
    instruction: '用这份模板批量生成 10 份采购合同，输出 DOCX',
  },
];

type AttachmentStatus = 'uploading' | 'ready' | 'error';

interface Attachment {
  key: string;
  name: string;
  sizeBytes: number;
  status: AttachmentStatus;
  uploadId?: string;
  message?: string;
}

let nextAttachmentId = 0;

function newAttachmentKey(): string {
  nextAttachmentId += 1;
  return `draft-${nextAttachmentId}`;
}

function newIdempotencyKey(): string {
  if (typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `task-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export interface WelcomeComposerProps {
  onCreated?: (taskId: string) => void;
  /** 已通过预检、可用于创建任务的上传 ID；供侧栏「新建任务」模态框复用。 */
  onUploadIdsChange?: (uploadIds: string[]) => void;
}

export function WelcomeComposer({
  onCreated,
  onUploadIdsChange,
}: WelcomeComposerProps) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const setTaskFilter = useShellStore((state) => state.setTaskFilter);
  const inputRef = useRef<HTMLInputElement>(null);
  const [instruction, setInstruction] = useState('');
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const idempotencyRef = useRef<{ payload: string; key: string } | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const uploadOne = useCallback(async (key: string, file: File) => {
    try {
      const record = await uploadFile(file);
      setAttachments((prev) =>
        prev.map((item) =>
          item.key === key
            ? {
                ...item,
                status: record.status === 'validated' ? 'ready' : 'error',
                uploadId: record.upload_id,
                message:
                  record.status === 'validated'
                    ? undefined
                    : record.preflight.warnings?.[0] ?? '预检未通过',
              }
            : item,
        ),
      );
    } catch (error) {
      setAttachments((prev) =>
        prev.map((item) =>
          item.key === key
            ? {
                ...item,
                status: 'error',
                message:
                  error instanceof ContractError
                    ? error.message
                    : '上传失败，请稍后重试',
              }
            : item,
        ),
      );
    }
  }, []);

  const addFiles = useCallback(
    (files: FileList | File[]) => {
      const incoming = Array.from(files);
      if (incoming.length === 0) return;

      setAttachments((prev) => {
        const room = MAX_UPLOAD_COUNT - prev.length;
        const accepted = incoming.slice(0, Math.max(room, 0));
        const next = [...prev];

        for (const file of accepted) {
          const key = newAttachmentKey();
          const check = validateLocalFile(file);
          if (!check.accepted) {
            next.push({
              key,
              name: file.name,
              sizeBytes: file.size,
              status: 'error',
              message: check.reason ?? '文件不符合要求',
            });
            continue;
          }
          next.push({
            key,
            name: file.name,
            sizeBytes: file.size,
            status: 'uploading',
          });
          void uploadOne(key, file);
        }

        return next;
      });
    },
    [uploadOne],
  );

  const removeAttachment = useCallback((key: string) => {
    setAttachments((prev) => prev.filter((item) => item.key !== key));
  }, []);

  const uploading = attachments.some((item) => item.status === 'uploading');
  const readyIds = attachments
    .filter((item) => item.status === 'ready' && item.uploadId)
    .map((item) => item.uploadId as string);
  const hasBlocked = attachments.some((item) => item.status === 'error');
  useEffect(() => {
    onUploadIdsChange?.(readyIds);
  }, [attachments, onUploadIdsChange]);

  const canSubmit =
    instruction.trim().length > 0 &&
    !uploading &&
    !hasBlocked &&
    !submitting;

  const submit = async () => {
    const text = instruction.trim();
    if (!text || submitting || uploading) return;

    setSubmitting(true);
    setErrorMessage(null);
    try {
      const payload = JSON.stringify({ instruction: text, upload_ids: readyIds });
      if (idempotencyRef.current?.payload !== payload) {
        idempotencyRef.current = { payload, key: newIdempotencyKey() };
      }
      const task = await createTask(
        { instruction: text, upload_ids: readyIds },
        idempotencyRef.current.key,
      );
      setInstruction('');
      setAttachments([]);
      idempotencyRef.current = null;
      await queryClient.invalidateQueries({ queryKey: ['tasks'] });
      setTaskFilter('all');
      onCreated?.(task.task_id);
      navigate(`/tasks/${task.task_id}`);
    } catch (error) {
      setErrorMessage(
        error instanceof ContractError ? error.message : '任务创建失败，请稍后重试',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className="welcome" aria-label="新建任务">
      <p className="welcome__kicker">本地文档智能体</p>
      <h1 className="welcome__title">
        让每一份文档，
        <br />
        都抵达交付标准。
      </h1>
      <p className="welcome__lead">
        上传 Word、Excel、PPT、PDF 或图片，一句话说明目标。
        <br />
        拆解、执行与验证都在本地完成，交付前由你验收。
      </p>

      <ul className="welcome__prompts">
        {PROMPTS.map((prompt) => (
          <li key={prompt.label}>
            <button
              type="button"
              className="welcome__prompt"
              onClick={() => setInstruction(prompt.instruction)}
            >
              <span>{prompt.label}</span>
              <span className="welcome__prompt-arrow" aria-hidden="true">
                ↗
              </span>
            </button>
          </li>
        ))}
      </ul>

      {errorMessage ? (
        <p className="welcome__error" role="alert">
          {errorMessage}
        </p>
      ) : null}

      <div
        className={`welcome-composer${uploading ? ' welcome-composer--busy' : ''}`}
        onDragOver={(event) => {
          event.preventDefault();
        }}
        onDrop={(event) => {
          event.preventDefault();
          if (event.dataTransfer?.files) addFiles(event.dataTransfer.files);
        }}
      >
        {attachments.length > 0 ? (
          <ul className="welcome-composer__chips">
            {attachments.map((item) => (
              <li
                key={item.key}
                className={`chip chip--${item.status}`}
                title={item.message ?? item.name}
              >
                <span className="chip__name">{item.name}</span>
                <span className="chip__size">{formatBytes(item.sizeBytes)}</span>
                {item.status === 'error' ? (
                  <span className="chip__state">预检未通过</span>
                ) : null}
                {item.status === 'ready' ? (
                  <span className="sr-only">预检通过</span>
                ) : null}
                <button
                  type="button"
                  className="chip__remove"
                  aria-label={`移除 ${item.name}`}
                  onClick={() => removeAttachment(item.key)}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        ) : null}

        <textarea
          className="welcome-composer__input"
          value={instruction}
          rows={2}
          placeholder="说清你要的结果，或把文件拖进来…"
          aria-label="任务说明"
          onChange={(event) => setInstruction(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault();
              void submit();
            }
          }}
        />

        <div className="welcome-composer__bar">
          <button
            type="button"
            className="welcome-composer__attach"
            aria-label="添加文件"
            onClick={() => inputRef.current?.click()}
          >
            <span aria-hidden="true">⌁</span>
          </button>
          <span className="welcome-composer__count">
            {instruction.length} / 8000
          </span>
          <span className="welcome-composer__hint">
            Enter 发送 · Shift + Enter 换行
          </span>
          <button
            type="button"
            className="welcome-composer__send"
            aria-label="发送任务说明"
            disabled={!canSubmit}
            onClick={() => void submit()}
          >
            {submitting ? '···' : '↑'}
          </button>
        </div>

        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          accept={ACCEPT}
          onChange={(event) => {
            if (event.target.files) addFiles(event.target.files);
            event.target.value = '';
          }}
        />
      </div>

      <p className="welcome__foot">原件只读 · 改动另存为新副本 · 验证通过后交付</p>
    </section>
  );
}
