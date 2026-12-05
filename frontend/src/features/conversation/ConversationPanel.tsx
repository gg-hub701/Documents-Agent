import { useQuery } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import type { ExecutionEvent, TaskDetail } from '../../lib/api/types';
import { TASK_EVENT_QUERY_KEYS } from '../../lib/sse/taskEvents';
import { JobDagTimelineView } from '../jobs/JobDagTimeline';
import { TemplateInspectionPanel } from '../templates/TemplateInspectionPanel';
import type { TemplateGenerationCheck } from '../templates/templates';
import { InstructionDock } from './InstructionDock';
import { buildConversationModel } from './messageModel';
import { TaskContextBar } from './TaskContextBar';
import {
  canStartNewTurn,
  newTurnDisabledReason,
} from './turnAvailability';
import './conversation.css';

export interface ConversationPanelProps {
  taskId: string;
  detail: TaskDetail;
  /**
   * 底部固定输入区。默认使用 T23 的 InstructionDock；
   * 接入 T42/T44 的基准选择后，由调用方传入 TurnComposer。
   */
  dock?: ReactNode;
  onViewResults?: (artifactId: string | null) => void;
  renderTemplateSubmit?: (check: TemplateGenerationCheck) => ReactNode;
}

/**
 * 中栏对话与最小执行时间线（T23）。
 * 消息来自 REST 轮次 + T16 已缓存的 SSE 事件；完整 DAG 交互由 T65/T66 扩展。
 */
export function ConversationPanel({
  taskId,
  detail,
  dock,
  onViewResults,
  renderTemplateSubmit,
}: ConversationPanelProps) {
  const eventsQuery = useQuery<ExecutionEvent[]>({
    queryKey: TASK_EVENT_QUERY_KEYS.timeline(taskId),
    queryFn: () => Promise.resolve<ExecutionEvent[]>([]),
    enabled: false,
    initialData: [],
    staleTime: Infinity,
  });
  const events = eventsQuery.data ?? [];
  const model = buildConversationModel(detail, events);
  const latestTemplateDiagnosis = [...events]
    .reverse()
    .find((event) => event.type === 'template.diagnosed');
  const newTurnDisabled = !canStartNewTurn(detail);
  const hasContent =
    model.groups.length > 0 ||
    model.taskNotices.length > 0 ||
    model.taskMessages.length > 0;

  return (
    <div className="conversation">
      <div
        className="conversation__scroller"
        data-testid="conversation-scroller"
        aria-label="对话与执行进度"
      >
        <TaskContextBar
          detail={detail}
          onViewResults={onViewResults}
        />

        {!hasContent ? (
          <div className="conversation__empty">
            <strong>任务已创建</strong>
            <span>指令和每一步执行进度会显示在这里。</span>
          </div>
        ) : null}

        {model.groups.length === 0 && model.taskNotices.length > 0 ? (
          <article className="conversation-message conversation-message--agent">
            <span className="conversation-message__role" aria-hidden="true">
              助手
            </span>
            <ul className="conversation-notices">
              {model.taskNotices.map((notice) => (
                <li
                  key={notice.id}
                  className={`conversation-notice conversation-notice--${notice.tone}`}
                >
                  {notice.text}
                </li>
              ))}
            </ul>
          </article>
        ) : null}

        {model.groups.length === 0
          ? model.taskMessages.map((message) => (
              <article
                key={message.id}
                className="conversation-message conversation-message--agent"
              >
                <span
                  className="conversation-message__role"
                  aria-hidden="true"
                >
                  {message.role === 'assistant' ? '助手' : '系统'}
                </span>
                <p className="conversation-message__text">
                  {message.content}
                </p>
              </article>
            ))
          : null}

        {model.groups.map((group) => (
          <section
            key={group.turnId}
            className="conversation-turn"
            aria-label={`第 ${group.sequence} 轮`}
          >
            <header className="conversation-turn__header">
              <span className="conversation-turn__index">
                第 {group.sequence} 轮
              </span>
              <span className="conversation-turn__status">
                {group.statusLabel}
              </span>
            </header>

            <article className="conversation-message conversation-message--user">
              <span className="conversation-message__role" aria-hidden="true">
                我
              </span>
              <p className="conversation-message__text">{group.instruction}</p>
            </article>

            {group.messages.map((message) => (
              <article
                key={message.id}
                className="conversation-message conversation-message--agent"
              >
                <span
                  className="conversation-message__role"
                  aria-hidden="true"
                >
                  {message.role === 'assistant' ? '助手' : '系统'}
                </span>
                <p className="conversation-message__text">
                  {message.content}
                </p>
              </article>
            ))}

            {group.notices.length > 0 ? (
              <article className="conversation-message conversation-message--agent">
                <span className="conversation-message__role" aria-hidden="true">
                  助手
                </span>
                <ul className="conversation-notices">
                  {group.notices.map((notice) => (
                    <li
                      key={notice.id}
                      className={`conversation-notice conversation-notice--${notice.tone}`}
                    >
                      {notice.text}
                    </li>
                  ))}
                </ul>
              </article>
            ) : (
              <p className="conversation-turn__pending">等待执行进度…</p>
            )}
          </section>
        ))}

        {latestTemplateDiagnosis ? (
          <TemplateInspectionPanel
            taskId={taskId}
            inspectionId={latestTemplateDiagnosis.data.inspection_id}
            renderSubmit={renderTemplateSubmit}
          />
        ) : null}

        <JobDagTimelineView
          jobs={detail.jobs ?? []}
          events={events}
          publishedArtifactIds={(detail.artifacts ?? [])
            .filter((artifact) => artifact.state === 'published')
            .map((artifact) => artifact.artifact_id)}
          publishedGroupIds={(detail.result_groups ?? [])
            .filter((group) => group.state === 'published')
            .map((group) => group.result_group_id)}
        />
      </div>

      <footer className="conversation__dock">
        {dock ?? (
          <InstructionDock
            taskId={taskId}
            disabled={newTurnDisabled}
            disabledReason={newTurnDisabledReason(detail)}
          />
        )}
      </footer>
    </div>
  );
}
