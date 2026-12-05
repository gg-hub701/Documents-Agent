import {
  CheckCircleFilled,
  ClockCircleOutlined,
  CloseCircleFilled,
  DeleteOutlined,
  LoadingOutlined,
  QuestionCircleOutlined,
  StopOutlined,
  SyncOutlined,
  WarningFilled,
} from '@ant-design/icons';
import type { ReactNode } from 'react';

import type { TaskStatus } from '../../lib/api/types';

type TaskStatusTone =
  | 'active'
  | 'success'
  | 'warning'
  | 'danger'
  | 'neutral';

interface TaskStatusMeta {
  label: string;
  tone: TaskStatusTone;
  icon: ReactNode;
}

const TASK_STATUS_META: Record<TaskStatus, TaskStatusMeta> = {
  queued: {
    label: '排队中',
    tone: 'active',
    icon: <ClockCircleOutlined />,
  },
  running: {
    label: '正在处理',
    tone: 'active',
    icon: <SyncOutlined spin />,
  },
  waiting_dependency: {
    label: '等待前置',
    tone: 'active',
    icon: <ClockCircleOutlined />,
  },
  validating: {
    label: '正在验证',
    tone: 'active',
    icon: <LoadingOutlined />,
  },
  repairing: {
    label: '正在修复',
    tone: 'warning',
    icon: <SyncOutlined spin />,
  },
  awaiting_clarification: {
    label: '等待补充',
    tone: 'warning',
    icon: <QuestionCircleOutlined />,
  },
  succeeded: {
    label: '已完成',
    tone: 'success',
    icon: <CheckCircleFilled />,
  },
  partial_success: {
    label: '部分成功',
    tone: 'warning',
    icon: <WarningFilled />,
  },
  warning: {
    label: '已完成',
    tone: 'success',
    icon: <CheckCircleFilled />,
  },
  failed: {
    label: '失败',
    tone: 'danger',
    icon: <CloseCircleFilled />,
  },
  interrupted: {
    label: '已中断',
    tone: 'neutral',
    icon: <StopOutlined />,
  },
  deleting: {
    label: '正在删除',
    tone: 'active',
    icon: <DeleteOutlined />,
  },
};

const ACTIVE_STATUSES = new Set<TaskStatus>([
  'queued',
  'running',
  'waiting_dependency',
  'validating',
  'repairing',
  'awaiting_clarification',
  'deleting',
]);

export function getTaskStatusMeta(status: TaskStatus): TaskStatusMeta {
  return TASK_STATUS_META[status];
}

export function isActiveTaskStatus(status: TaskStatus): boolean {
  return ACTIVE_STATUSES.has(status);
}

export function TaskStatusLabel({ status }: { status: TaskStatus }) {
  const meta = getTaskStatusMeta(status);
  return (
    <span
      className={`task-status task-status--${meta.tone}`}
      aria-label={`状态：${meta.label}`}
    >
      <span aria-hidden="true">{meta.icon}</span>
      <span>{meta.label}</span>
    </span>
  );
}
