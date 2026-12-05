import {
  CheckCircleFilled,
  ClockCircleOutlined,
  CloseCircleFilled,
  LoadingOutlined,
  MinusCircleOutlined,
  StopOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import type { ReactNode } from 'react';

import type { JobStatus, JobType } from '../../lib/api/types';

type JobStatusTone = 'active' | 'success' | 'warning' | 'danger' | 'neutral';

interface JobStatusMeta {
  label: string;
  tone: JobStatusTone;
  icon: ReactNode;
}

/** Design.md §12.6：状态必须同时有文字、图标和颜色，且不暴露模型内部步骤 */
const JOB_STATUS_META: Record<JobStatus, JobStatusMeta> = {
  planned: {
    label: '已计划',
    tone: 'neutral',
    icon: <ClockCircleOutlined />,
  },
  waiting_dependency: {
    label: '等待前驱',
    tone: 'neutral',
    icon: <ClockCircleOutlined />,
  },
  analyzing: {
    label: '正在读取',
    tone: 'active',
    icon: <LoadingOutlined />,
  },
  profiling_template: {
    label: '正在诊断模板',
    tone: 'active',
    icon: <LoadingOutlined />,
  },
  converting: {
    label: '正在转换',
    tone: 'active',
    icon: <SyncOutlined spin />,
  },
  generating: {
    label: '正在生成',
    tone: 'active',
    icon: <SyncOutlined spin />,
  },
  modifying: {
    label: '正在修改',
    tone: 'active',
    icon: <SyncOutlined spin />,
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
  succeeded: {
    label: '已完成',
    tone: 'success',
    icon: <CheckCircleFilled />,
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
  blocked: {
    label: '被阻塞',
    tone: 'danger',
    icon: <MinusCircleOutlined />,
  },
  interrupted: {
    label: '已中断',
    tone: 'neutral',
    icon: <StopOutlined />,
  },
};

const JOB_TYPE_LABELS: Record<JobType, string> = {
  read: '读取',
  edit: '编辑',
  convert: '转换',
  template_generate: '模板生成',
  generate_from_scratch: '从零生成',
  image_compose: '图片合成',
};

export function getJobStatusMeta(status: JobStatus): JobStatusMeta {
  return JOB_STATUS_META[status];
}

export function getJobTypeLabel(jobType: JobType): string {
  return JOB_TYPE_LABELS[jobType];
}

export function JobStatusLabel({ status }: { status: JobStatus }) {
  const meta = getJobStatusMeta(status);
  return (
    <span
      className={`job-status job-status--${meta.tone}`}
      aria-label={`步骤状态：${meta.label}`}
    >
      <span aria-hidden="true">{meta.icon}</span>
      <span>{meta.label}</span>
    </span>
  );
}
