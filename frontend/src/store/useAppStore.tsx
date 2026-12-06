import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { Message, Session, TaskStatus, UploadRecord } from '../types';
import { nowISO, uid } from '../lib/format';
import {
  ApiError,
  answerClarification as answerClarificationApi,
  cancelClarification as cancelClarificationApi,
  createTask,
  createTurn,
  deleteTask,
  getTask,
  listTasks,
  taskEventsUrl,
  uploadFile,
} from '../api/client';
import { isActiveStatus, toSession, toSessionStub } from '../services/backend/map';

export type DialogKind = 'share' | 'export' | 'delete' | 'help' | null;
export type RightTab = 'preview' | 'lineage' | 'validation';
export type Connection = 'connected' | 'reconnecting' | 'offline';

export interface Toast {
  id: string;
  kind: 'success' | 'error' | 'info';
  text: string;
}

export interface AppState {
  sessions: Session[];
  activeId: string | null;
  mode: 'real';
  streaming: boolean;
  connection: Connection;
  pendingTurn: null;
  toasts: Toast[];
  dialog: DialogKind;
  dialogTarget: string | null;
  sidebarOpen: boolean;
  rightOpen: boolean;
  rightTab: RightTab;
  previewPage: number;
  viewSource: 'original' | 'result';
  selectedArtifactId: string | null;
  previewUploadId: string | null;
  search: string;
  draft: string;
}

interface Actions {
  selectSession: (id: string) => void;
  newSession: () => string;
  deleteSession: (id: string) => Promise<void>;
  sendMessage: (text: string) => Promise<void>;
  stopGeneration: () => void;
  answerClarification: (value: string) => Promise<void>;
  cancelClarification: () => Promise<void>;
  uploadFiles: (files: File[]) => Promise<void>;
  removeUpload: (uploadId: string) => Promise<void>;
  setUploadRole: (uploadId: string, role: UploadRecord['role']) => void;
  toast: (text: string, kind?: Toast['kind']) => void;
  showDialog: (kind: DialogKind, targetId?: string | null) => void;
  setUi: (patch: Partial<AppState>) => void;
  toggleMode: () => void;
  regenerate: () => Promise<void>;
}

const TASK_HASH = /^#\/tasks\/([0-9a-f-]{36})$/i;

function readHashTaskId(): string | null {
  const matched = TASK_HASH.exec(window.location.hash);
  return matched ? matched[1] : null;
}

function writeHashTaskId(id: string | null): void {
  const next = id && !id.startsWith('local-') ? `#/tasks/${id}` : '#/tasks';
  if (window.location.hash !== next) {
    window.history.replaceState(null, '', next);
  }
}

export interface AppContextValue {
  state: AppState;
  active: Session | null;
  actions: Actions;
}

const AppContext = createContext<AppContextValue | null>(null);

function loadSidebar(): boolean {
  try {
    const saved = localStorage.getItem('docagent.sidebar.v1');
    if (saved === 'closed') return false;
    if (saved === 'open') return true;
  } catch {
    /* localStorage 不可用时按默认展开 */
  }
  return typeof window.matchMedia === 'function'
    ? window.matchMedia('(min-width: 901px)').matches
    : true;
}

const initialState: AppState = {
  sessions: [],
  activeId: null,
  mode: 'real',
  streaming: false,
  connection: 'connected',
  pendingTurn: null,
  toasts: [],
  dialog: null,
  dialogTarget: null,
  sidebarOpen: loadSidebar(),
  rightOpen: false,
  rightTab: 'preview',
  previewPage: 1,
  viewSource: 'result',
  selectedArtifactId: null,
  previewUploadId: null,
  search: '',
  draft: '',
};

let localSeq = 0;

function errorText(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return '请求失败，请稍后重试';
}

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<AppState>(initialState);
  const stateRef = useRef(state);
  stateRef.current = state;

  const sourceRef = useRef<EventSource | null>(null);
  const refreshTimerRef = useRef<number | null>(null);

  const setUi = useCallback((patch: Partial<AppState>) => {
    setState((prev) => ({ ...prev, ...patch }));
  }, []);

  const toast = useCallback((text: string, kind: Toast['kind'] = 'info') => {
    const duplicate = stateRef.current.toasts.some((entry) => entry.text === text);
    if (duplicate) return;
    const item: Toast = { id: uid('toast'), kind, text };
    setState((prev) => ({ ...prev, toasts: [...prev.toasts, item].slice(-4) }));
    window.setTimeout(() => {
      setState((prev) => ({
        ...prev,
        toasts: prev.toasts.filter((entry) => entry.id !== item.id),
      }));
    }, 3600);
  }, []);

  const patchSession = useCallback(
    (sessionId: string, updater: (session: Session) => Session) => {
      setState((prev) => ({
        ...prev,
        sessions: prev.sessions.map((session) =>
          session.id === sessionId ? updater(session) : session,
        ),
      }));
    },
    [],
  );

  const upsertSession = useCallback((session: Session) => {
    setState((prev) => {
      const index = prev.sessions.findIndex((item) => item.id === session.id);
      const sessions =
        index >= 0
          ? prev.sessions.map((item) => (item.id === session.id ? session : item))
          : [session, ...prev.sessions];
      return { ...prev, sessions };
    });
  }, []);

  const loadTask = useCallback(
    async (taskId: string) => {
      try {
        const detail = await getTask(taskId);
        upsertSession(toSession(detail));
        setState((prev) => ({
          ...prev,
          streaming: isActiveStatus(detail.status),
        }));
        return detail;
      } catch (error) {
        toast(errorText(error), 'error');
        return null;
      }
    },
    [toast, upsertSession],
  );

  const refreshTasks = useCallback(async () => {
    try {
      const page = await listTasks();
      setState((prev) => {
        const known = new Map(prev.sessions.map((session) => [session.id, session]));
        const sessions = page.items.map((item) => {
          const existing = known.get(item.task_id);
          return existing
            ? { ...existing, title: item.title, status: item.status as TaskStatus, updated_at: item.updated_at }
            : toSessionStub(item);
        });
        return { ...prev, sessions, connection: 'connected' };
      });
    } catch {
      setState((prev) => ({ ...prev, connection: 'offline' }));
      toast('本地后端暂时连不上，稍后会自动重试', 'info');
    }
  }, [toast]);

  const closeStream = useCallback(() => {
    sourceRef.current?.close();
    sourceRef.current = null;
  }, []);

  const scheduleRefresh = useCallback(
    (taskId: string) => {
      if (refreshTimerRef.current) window.clearTimeout(refreshTimerRef.current);
      refreshTimerRef.current = window.setTimeout(() => {
        void loadTask(taskId);
      }, 220);
    },
    [loadTask],
  );

  const watchTask = useCallback(
    (taskId: string) => {
      closeStream();
      const source = new EventSource(taskEventsUrl(taskId));
      sourceRef.current = source;
      setState((prev) => ({ ...prev, connection: 'connected' }));

      const handle = () => scheduleRefresh(taskId);
      const types = [
        'task.queued',
        'task.started',
        'plan.created',
        'clarification.required',
        'job.waiting',
        'job.status',
        'job.blocked',
        'tool.started',
        'tool.finished',
        'validation.finished',
        'artifact.ready',
        'turn.finished',
        'task.finished',
      ];
      for (const type of types) {
        source.addEventListener(type, (event) => {
          handle();
          if (type === 'task.finished' || type === 'turn.finished') {
            window.setTimeout(() => {
              void loadTask(taskId);
            }, 320);
          }
          try {
            const parsed = JSON.parse((event as MessageEvent<string>).data) as {
              data?: { message?: string };
            };
            const message = parsed.data?.message;
            if (message && (type === 'artifact.ready' || type === 'task.finished')) {
              toast(message, type === 'artifact.ready' ? 'success' : 'info');
            }
          } catch {
            /* 单条事件解析失败不影响流 */
          }
        });
      }
      source.onerror = () => {
        source.close();
        sourceRef.current = null;
        setState((prev) => ({ ...prev, connection: 'offline' }));
      };
    },
    [closeStream, loadTask, scheduleRefresh, toast],
  );

  const selectSessionRef = useRef<(id: string) => void>(() => {});

  useEffect(() => {
    void refreshTasks().then(() => {
      const fromHash = readHashTaskId();
      if (fromHash && stateRef.current.sessions.some((item) => item.id === fromHash)) {
        selectSessionRef.current(fromHash);
      }
    });
    return () => {
      closeStream();
      if (refreshTimerRef.current) window.clearTimeout(refreshTimerRef.current);
    };
  }, [closeStream, refreshTasks]);

  const selectSession = useCallback(
    (id: string) => {
      writeHashTaskId(id);
      setUi({ activeId: id, rightOpen: false, previewPage: 1 });
      const session = stateRef.current.sessions.find((item) => item.id === id);
      if (session && session.messages.length === 0) {
        void loadTask(id).then((detail) => {
          if (detail && isActiveStatus(detail.status)) watchTask(id);
        });
      } else if (session && isActiveStatus(session.status)) {
        watchTask(id);
      }
    },
    [loadTask, setUi, watchTask],
  );

  selectSessionRef.current = selectSession;

  useEffect(() => {
    const onHashChange = () => {
      const id = readHashTaskId();
      if (id && stateRef.current.sessions.some((item) => item.id === id)) {
        selectSessionRef.current(id);
      }
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const newSession = useCallback(() => {
    writeHashTaskId(null);
    localSeq += 1;
    const session: Session = {
      id: `local-${Date.now()}-${localSeq}`,
      title: '新任务',
      status: 'queued',
      created_at: nowISO(),
      updated_at: nowISO(),
      messages: [],
      uploads: [],
      artifacts: [],
      jobs: [],
    };
    setState((prev) => ({
      ...prev,
      sessions: [session, ...prev.sessions],
      activeId: session.id,
      rightOpen: false,
      selectedArtifactId: null,
      previewUploadId: null,
      draft: '',
    }));
    return session.id;
  }, []);

  const deleteSession = useCallback(
    async (id: string) => {
      if (id.startsWith('local-')) {
        setState((prev) => ({
          ...prev,
          sessions: prev.sessions.filter((item) => item.id !== id),
          activeId: prev.activeId === id ? null : prev.activeId,
        }));
        return;
      }
      try {
        await deleteTask(id);
        closeStream();
        if (stateRef.current.activeId === id) {
          writeHashTaskId(null);
        }
        setState((prev) => ({
          ...prev,
          sessions: prev.sessions.filter((item) => item.id !== id),
          activeId: prev.activeId === id ? null : prev.activeId,
        }));
        toast('任务已删除', 'success');
      } catch (error) {
        toast(errorText(error), 'error');
      }
    },
    [closeStream, toast],
  );

  const draftSeq = useRef(0);

  const createDraftSession = useCallback((): Session => {
    const now = nowISO();
    draftSeq.current += 1;
    const session: Session = {
      id: `local-${Date.now()}-${draftSeq.current}`,
      title: '新任务',
      status: 'queued',
      created_at: now,
      updated_at: now,
      messages: [],
      uploads: [],
      artifacts: [],
      jobs: [],
    };
    writeHashTaskId(null);
    setState((prev) => ({
      ...prev,
      sessions: [session, ...prev.sessions],
      activeId: session.id,
    }));
    return session;
  }, []);

  const submit = useCallback(
    async (session: Session, text: string) => {
      const uploadIds = session.uploads
        .filter((item) => item.status === 'validated')
        .map((item) => item.upload_id);
      const isLocal = session.id.startsWith('local-');

      const userMessage: Message = {
        id: uid('msg'),
        role: 'user',
        content: text,
        created_at: nowISO(),
        attachments: session.uploads.length > 0 ? session.uploads : undefined,
      };

      setState((prev) => ({
        ...prev,
        streaming: true,
        draft: '',
        sessions: prev.sessions.map((item) =>
          item.id === session.id
            ? {
                ...item,
                title: item.title === '新任务' ? text.slice(0, 28) : item.title,
                status: 'running',
                updated_at: nowISO(),
                messages: [...item.messages, userMessage],
                uploads: [],
              }
            : item,
        ),
      }));

      try {
        const detail = isLocal
          ? await createTask(text, uploadIds)
          : await createTurn(session.id, text, uploadIds);

        const created = toSession(detail);
        if (isLocal) {
          setState((prev) => ({
            ...prev,
            sessions: prev.sessions.map((item) =>
              item.id === session.id ? created : item,
            ),
            activeId: created.id,
          }));
        } else {
          upsertSession({ ...created, messages: created.messages.length > 0 ? created.messages : [] });
        }
        writeHashTaskId(detail.task_id);
        watchTask(detail.task_id);
      } catch (error) {
        toast(errorText(error), 'error');
        setState((prev) => ({ ...prev, streaming: false }));
      }
    },
    [toast, upsertSession, watchTask],
  );

  const sendMessage = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      const current = stateRef.current;
      const session =
        current.sessions.find((item) => item.id === current.activeId) ??
        createDraftSession();
      if (current.streaming) {
        toast('当前轮次还在执行，完成后再发送', 'info');
        return;
      }
      await submit(session, trimmed);
    },
    [createDraftSession, submit, toast],
  );

  const regenerate = useCallback(async () => {
    const current = stateRef.current;
    const session = current.sessions.find((item) => item.id === current.activeId);
    const lastUser = [...(session?.messages ?? [])]
      .reverse()
      .find((item) => item.role === 'user');
    if (!session || !lastUser) return;
    await submit(session, lastUser.content);
  }, [submit]);

  const stopGeneration = useCallback(() => {
    toast('当前后端版本不支持中断，任务会继续执行到结束', 'info');
  }, [toast]);

  const pendingClarification = useCallback(() => {
    const current = stateRef.current;
    const session = current.sessions.find((item) => item.id === current.activeId);
    if (!session) return null;
    const clarification = session.messages
      .flatMap((message) => (message.clarification ? [message.clarification] : []))
      .find((item) => item.status === 'pending');
    return clarification ? { sessionId: session.id, clarification } : null;
  }, []);

  const answerClarification = useCallback(
    async (value: string) => {
      const trimmed = value.trim();
      if (!trimmed) return;
      const pending = pendingClarification();
      if (!pending) {
        await sendMessage(trimmed);
        return;
      }
      try {
        await answerClarificationApi(
          pending.sessionId,
          pending.clarification.id,
          trimmed,
        );
        await loadTask(pending.sessionId);
        setState((prev) => ({ ...prev, streaming: true }));
        watchTask(pending.sessionId);
      } catch (error) {
        toast(errorText(error), 'error');
      }
    },
    [errorText, loadTask, pendingClarification, sendMessage, toast, watchTask],
  );

  const cancelClarification = useCallback(async () => {
    const pending = pendingClarification();
    if (!pending) return;
    try {
      await cancelClarificationApi(pending.sessionId, pending.clarification.id);
      await loadTask(pending.sessionId);
      toast('已结束本轮追问，可以继续补充指令', 'info');
    } catch (error) {
      toast(errorText(error), 'error');
    }
  }, [errorText, loadTask, pendingClarification, toast]);

  const uploadFiles = useCallback(
    async (files: File[]) => {
      const current = stateRef.current;
      const sessionId = current.activeId ?? createDraftSession().id;

      for (const file of files) {
        const placeholder: UploadRecord = {
          upload_id: `pending-${uid('up')}`,
          original_name: file.name,
          format: file.name.split('.').pop()?.toLowerCase() ?? '',
          size_bytes: file.size,
          status: 'uploading',
        };
        patchSession(sessionId, (session) => ({
          ...session,
          uploads: [...session.uploads, placeholder],
        }));

        try {
          const record = await uploadFile(file);
          patchSession(sessionId, (session) => ({
            ...session,
            uploads: session.uploads.map((item) =>
              item.upload_id === placeholder.upload_id
                ? {
                    ...item,
                    upload_id: record.upload_id,
                    status: record.status === 'validated' ? 'validated' : 'failed',
                    format: record.format,
                    preflight: {
                      page_count: record.preflight?.page_count ?? null,
                      row_count: record.preflight?.row_count ?? null,
                      slide_count: record.preflight?.slide_count ?? null,
                      template_candidate: record.preflight?.template_candidate ?? false,
                      warnings: record.preflight?.warnings ?? [],
                    },
                  }
                : item,
            ),
          }));
        } catch (error) {
          patchSession(sessionId, (session) => ({
            ...session,
            uploads: session.uploads.map((item) =>
              item.upload_id === placeholder.upload_id
                ? { ...item, status: 'failed', error: errorText(error) }
                : item,
            ),
          }));
          toast(`${file.name}：${errorText(error)}`, 'error');
        }
      }
    },
    [createDraftSession, patchSession, toast],
  );

  const removeUpload = useCallback(
    async (uploadId: string) => {
      const sessionId = stateRef.current.activeId;
      if (!sessionId) return;
      patchSession(sessionId, (session) => ({
        ...session,
        uploads: session.uploads.filter((item) => item.upload_id !== uploadId),
      }));
      if (!uploadId.startsWith('pending-')) {
        try {
          await fetch(`/api/v1/uploads/${encodeURIComponent(uploadId)}`, {
            method: 'DELETE',
            headers: { 'X-Doc-Agent-Request': '1' },
          });
        } catch {
          /* 删除失败不阻塞界面，附件已从本地列表移除 */
        }
      }
    },
    [patchSession],
  );

  const setUploadRole = useCallback(
    (uploadId: string, role: UploadRecord['role']) => {
      const sessionId = stateRef.current.activeId;
      if (!sessionId) return;
      patchSession(sessionId, (session) => ({
        ...session,
        uploads: session.uploads.map((item) =>
          item.upload_id === uploadId ? { ...item, role } : item,
        ),
      }));
    },
    [patchSession],
  );

  const showDialog = useCallback(
    (kind: DialogKind, targetId: string | null = null) => {
      setUi({ dialog: kind, dialogTarget: targetId });
    },
    [setUi],
  );

  const toggleMode = useCallback(() => {
    toast('当前版本只接入真实后端（/api/v1）', 'info');
  }, [toast]);

  const active = useMemo(
    () => state.sessions.find((session) => session.id === state.activeId) ?? null,
    [state.activeId, state.sessions],
  );

  const actions = useMemo<Actions>(
    () => ({
      selectSession,
      newSession,
      deleteSession,
      sendMessage,
      stopGeneration,
      answerClarification,
      cancelClarification,
      uploadFiles,
      removeUpload,
      setUploadRole,
      toast,
      showDialog,
      setUi,
      toggleMode,
      regenerate,
    }),
    [
      answerClarification,
      cancelClarification,
      deleteSession,
      newSession,
      regenerate,
      removeUpload,
      selectSession,
      sendMessage,
      setUi,
      setUploadRole,
      showDialog,
      stopGeneration,
      toast,
      toggleMode,
      uploadFiles,
    ],
  );

  const value = useMemo<AppContextValue>(() => ({ state, active, actions }), [active, actions, state]);
  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp 必须在 AppProvider 内使用');
  return ctx;
}
