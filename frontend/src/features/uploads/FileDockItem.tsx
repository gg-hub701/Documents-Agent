/**
 * 上传列表中的单个文件项：展示文件名、格式、大小、预检状态、警告和移除入口。
 * 失败/被拒绝的文件带失败标识，不能被选中进入任务提交。
 */
import { CloseOutlined } from '@ant-design/icons';
import { Button, Tag, Tooltip } from 'antd';

import { withoutWarningWording } from '../../lib/text/neutralize';

import type { FileRole, UploadRecord, UploadStatus } from '../../lib/api/types';
import { formatBytes } from './validation';
import { FileRoleBadge } from './FileRoleBadge';

export const UPLOAD_STATUS_LABELS: Readonly<Record<UploadStatus, string>> = {
  staged: '已暂存',
  validating: '预检中',
  validated: '预检通过',
  rejected: '已拒绝',
  consumed: '已使用',
  expired: '已过期',
  deleting: '移除中',
};

const STATUS_COLORS: Readonly<Record<UploadStatus, string>> = {
  staged: 'default',
  validating: 'processing',
  validated: 'success',
  rejected: 'error',
  consumed: 'default',
  expired: 'warning',
  deleting: 'default',
};

/** FileDock 内部使用的上传条目：本地浅校验失败时没有 UploadRecord。 */
export interface UploadItem {
  /** 本地稳定键（File 对象引用或后端 upload_id）。 */
  key: string;
  fileName: string;
  sizeBytes: number;
  formatLabel: string;
  status: UploadStatus | 'rejected';
  /** 本地浅校验或后端预检给出的可读原因。 */
  reason?: string | null;
  warnings?: string[];
  candidateRoles?: FileRole[];
  record?: UploadRecord;
  /** 本地浅校验未通过，不能提交。 */
  localRejected?: boolean;
}

export interface FileDockItemProps {
  item: UploadItem;
  onRemove: (key: string) => void;
}

export function FileDockItem({ item, onRemove }: FileDockItemProps) {
  const rejected = item.status === 'rejected' || item.localRejected === true;
  const warnings = item.warnings ?? [];

  return (
    <li className={`file-dock-item${rejected ? ' file-dock-item--rejected' : ''}`}>
      <div className="file-dock-item__main">
        <span className="file-dock-item__name" title={item.fileName}>
          {item.fileName}
        </span>
        <span className="file-dock-item__meta">
          <Tag>{item.formatLabel}</Tag>
          <span className="file-dock-item__size">{formatBytes(item.sizeBytes)}</span>
          {item.candidateRoles?.length ? (
            item.candidateRoles.map((role) => (
              <FileRoleBadge key={role} role={role} />
            ))
          ) : (
            <FileRoleBadge role={null} />
          )}
          <Tag color={rejected ? 'error' : STATUS_COLORS[item.status as UploadStatus]}>
            {rejected ? '已拒绝' : UPLOAD_STATUS_LABELS[item.status as UploadStatus]}
          </Tag>
        </span>
        {item.reason ? (
          <span className="file-dock-item__reason">{item.reason}</span>
        ) : null}
        {warnings.length > 0 ? (
          <ul className="file-dock-item__warnings">
            {warnings.map((warning) => (
              <li key={warning}>{withoutWarningWording(warning)}</li>
            ))}
          </ul>
        ) : null}
      </div>
      <Tooltip title="移除文件">
        <Button
          type="text"
          size="small"
          aria-label={`移除 ${item.fileName}`}
          icon={<CloseOutlined />}
          onClick={() => onRemove(item.key)}
        />
      </Tooltip>
    </li>
  );
}
