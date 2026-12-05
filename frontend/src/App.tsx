import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  ConfigProvider,
  Segmented,
  Skeleton,
} from 'antd';
import {
  ReloadOutlined,
} from '@ant-design/icons';
import {
  QueryClientProvider,
  useQuery,
} from '@tanstack/react-query';
import {
  Navigate,
  Route,
  Routes,
  useParams,
} from 'react-router-dom';

import { AppShell } from './components/AppShell';
import { PrivacyPage } from './app/PrivacyPage';
import { queryClient } from './app/queryClient';
import {
  isWorkspaceView,
  useShellStore,
  type WorkspaceView,
} from './app/shellStore';
import { appTheme } from './app/theme';
import { TurnComposer } from './features/baselines/TurnComposer';
import { listBaselineCandidates } from './features/baselines/baselines';
import { ResultsPanel } from './features/results/ResultsPanel';
import { TaskSidebar } from './features/tasks/TaskSidebar';
import { TaskStatusLabel } from './features/tasks/taskStatus';
import { ConversationPanel } from './features/conversation/ConversationPanel';
import {
  canStartNewTurn,
  newTurnDisabledReason,
} from './features/conversation/turnAvailability';
import { JobTimeline } from './features/jobs/JobTimeline';
import { usePreviewStore } from './features/preview/previewStore';
import { FileDock } from './features/uploads/FileDock';
import type { UploadItem } from './features/uploads/FileDockItem';
import { getTaskDetail } from './lib/api/client';
import {
  TASK_EVENT_QUERY_KEYS,
} from './lib/sse/taskEvents';
import { useTaskEvents } from './lib/sse/useTaskEvents';

// 纸面视觉层最后加载：覆盖 Ant Design 默认外观，不改变业务结构。
import './styles/paper.css';

const VIEW_OPTIONS: { label: string; value: WorkspaceView }[] = [
  { label: '对话', value: 'conversation' },
  { label: '执行时间线', value: 'timeline' },
];

const VIEW_CONTENT: Record<
  WorkspaceView,
  { emptyTitle: string; emptyDescription: string }
> = {
  conversation: {
    emptyTitle: '等待任务指令',
    emptyDescription: '新建任务后，对话和回答会显示在这里。',
  },
  timeline: {
    emptyTitle: '暂无执行记录',
    emptyDescription: '任务开始后，执行步骤和状态会显示在这里。',
  },
  results: {
    emptyTitle: '暂无可发布产物',
    emptyDescription: '验证通过并发布的结果会显示在这里。',
  },
};

const EVENT_CONNECTION_LABELS = {
  idle: '未连接',
  connecting: '正在连接',
  live: '实时同步',
  reconnecting: '正在重连',
  unavailable: '实时同步不可用',
} as const;

function WorkspacePage({ taskId }: { taskId?: string }) {
  const activeView = useShellStore((state) => state.activeView);
  const setActiveView = useShellStore((state) => state.setActiveView);
  const selectArtifact = usePreviewStore((state) => state.selectArtifact);
  const setPreviewView = usePreviewStore((state) => state.setView);
  const selectedArtifactId = usePreviewStore(
    (state) => state.selectedArtifactId,
  );
  const eventConnection = useTaskEvents(taskId);
  const content = VIEW_CONTENT[activeView];
  const [uploadIds, setUploadIds] = useState<string[]>([]);
  const [canvasOpen, setCanvasOpen] = useState(false);
  const autoOpenedTask = useRef<string | null>(null);
  const uploadItemsChanged = useCallback((items: UploadItem[]) => {
    setUploadIds(
      items
        .filter(
          (item) =>
            !item.localRejected &&
            item.record?.status === 'validated',
        )
        .map((item) => item.record!.upload_id),
    );
  }, []);
  const taskQuery = useQuery({
    queryKey: TASK_EVENT_QUERY_KEYS.detail(taskId ?? ''),
    queryFn: () => getTaskDetail(taskId!),
    enabled: Boolean(taskId),
  });
  const pageTitle =
    taskQuery.data?.title ?? (taskId ? '任务工作台' : '新建任务');
  const artifactCount = taskQuery.data?.artifacts?.length ?? 0;

  // 换任务时收起画布，避免上一个任务的产物留在画面上。
  useEffect(() => {
    setCanvasOpen(false);
  }, [taskId]);

  // 任务首次出现产物时自动展开画布（每个任务只自动展开一次）。
  // 窄屏不自动展开：画布在那里是覆盖式浮层，一进来就盖住对话没有好处。
  useEffect(() => {
    if (!taskId || artifactCount === 0) return;
    if (
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(max-width: 1099px)').matches
    ) {
      return;
    }
    if (autoOpenedTask.current === taskId) return;
    autoOpenedTask.current = taskId;
    setCanvasOpen(true);
  }, [artifactCount, taskId]);

  // 点击对话里的产物即打开画布。
  useEffect(() => {
    if (selectedArtifactId) setCanvasOpen(true);
  }, [selectedArtifactId]);

  useEffect(() => {
    if (!canvasOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setCanvasOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [canvasOpen]);

  return (
    <AppShell
      canvasOpen={canvasOpen}
      sidebar={<TaskSidebar selectedTaskId={taskId} uploadIds={uploadIds} />}
      topbar={
        <>
          <div className="topbar__crumb">
            <h1 className="panel-title" title={pageTitle}>
              {pageTitle}
            </h1>
            {taskQuery.data ? (
              <span className="task-header-status">
                <TaskStatusLabel status={taskQuery.data.status} />
              </span>
            ) : null}
            {taskId ? (
              <span
                className={`event-dot event-dot--${eventConnection}`}
                title={EVENT_CONNECTION_LABELS[eventConnection]}
              >
                <span className="event-dot__mark" aria-hidden="true" />
                <span className="sr-only">
                  {EVENT_CONNECTION_LABELS[eventConnection]}
                </span>
              </span>
            ) : null}
          </div>
          <Segmented
            className="workspace-switcher"
            options={VIEW_OPTIONS}
            value={activeView}
            onChange={(value) => {
              if (isWorkspaceView(value)) setActiveView(value);
            }}
          />
          {taskId ? (
            <Button
              type="text"
              className={
                canvasOpen
                  ? 'canvas-toggle canvas-toggle--on'
                  : 'canvas-toggle'
              }
              aria-pressed={canvasOpen}
              onClick={() => setCanvasOpen((open) => !open)}
            >
              结果
              {artifactCount > 0 ? (
                <span className="canvas-toggle__count">{artifactCount}</span>
              ) : null}
            </Button>
          ) : null}
        </>
      }
      center={
        <>
          <div
            className={
              taskId && activeView === 'conversation'
                ? 'panel-content panel-content--conversation'
                : 'panel-content'
            }
          >
            {taskQuery.isError ? (
              <Alert
                className="task-detail-error"
                type="error"
                showIcon
                message="任务详情加载失败"
                action={
                  <Button
                    type="link"
                    size="small"
                    icon={<ReloadOutlined />}
                    aria-label="重试加载任务详情"
                    onClick={() => void taskQuery.refetch()}
                  >
                    重试
                  </Button>
                }
              />
            ) : null}
            {!taskId && activeView === 'conversation' ? (
              <div className="center-welcome">
                <p className="center-welcome__statement">
                  先放文件，
                  <br />
                  再说清目标。
                </p>
                <p className="center-welcome__lead">
                  Word、Excel、PPT、PDF 或图片，拖进来即可；随后用左侧的「新建任务」说明你要的结果。
                </p>
                <div className="center-welcome__dock">
                  <FileDock onItemsChange={uploadItemsChanged} />
                </div>
                <p className="center-welcome__foot">
                  原件只读 · 改动另存为新副本 · 验证通过后交付
                </p>
              </div>
            ) : null}

            {taskId && activeView === 'conversation' ? (
              taskQuery.data ? (
                <ConversationPanel
                  taskId={taskId}
                  detail={taskQuery.data}
                  onViewResults={(artifactId) => {
                    selectArtifact(artifactId);
                    setPreviewView('result');
                    setCanvasOpen(true);
                  }}
                  dock={
                    listBaselineCandidates(taskQuery.data).length > 0 ? (
                      <TurnComposer
                        task={taskQuery.data}
                        disabled={!canStartNewTurn(taskQuery.data)}
                        disabledReason={newTurnDisabledReason(taskQuery.data)}
                      />
                    ) : undefined
                  }
                />
              ) : taskQuery.isError ? null : (
                <div className="conversation-loading">
                  <Skeleton active paragraph={{ rows: 6 }} />
                </div>
              )
            ) : null}

            {activeView === 'timeline' ? (
              taskId && taskQuery.data ? (
                <JobTimeline jobs={taskQuery.data.jobs ?? []} />
              ) : (
                <div className="panel-placeholder">
                  <div>
                    <strong>{content.emptyTitle}</strong>
                    <span>{content.emptyDescription}</span>
                  </div>
                </div>
              )
            ) : null}

          </div>
        </>
      }
      canvas={<ResultsPanel taskId={taskId} />}
    />
  );
}

function TaskWorkspacePage() {
  const { taskId } = useParams<{ taskId: string }>();
  return <WorkspacePage taskId={taskId} />;
}

export default function App() {
  return (
    <ConfigProvider theme={appTheme}>
      <QueryClientProvider client={queryClient}>
        <Routes>
          <Route path="/" element={<Navigate replace to="/tasks" />} />
          <Route path="/tasks" element={<WorkspacePage />} />
          <Route path="/tasks/:taskId" element={<TaskWorkspacePage />} />
          <Route path="/privacy" element={<PrivacyPage />} />
          <Route path="*" element={<Navigate replace to="/tasks" />} />
        </Routes>
      </QueryClientProvider>
    </ConfigProvider>
  );
}
