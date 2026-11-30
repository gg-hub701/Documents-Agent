import { useState } from 'react';
import {
  Alert,
  Button,
  Segmented,
  Skeleton,
} from 'antd';
import {
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import { useInfiniteQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import { useShellStore, type TaskFilter } from '../../app/shellStore';
import { listTasks } from '../../lib/api/client';
import type { TaskSummary } from '../../lib/api/types';
import { CreateTaskModal } from './CreateTaskModal';
import {
  formatTaskUpdatedAt,
  matchesTaskFilter,
} from './taskFilters';
import { TaskStatusLabel } from './taskStatus';
import './tasks.css';

const FILTER_OPTIONS: { label: string; value: TaskFilter }[] = [
  { label: '全部', value: 'all' },
  { label: '进行中', value: 'active' },
  { label: '已结束', value: 'finished' },
];

export interface TaskSidebarProps {
  selectedTaskId?: string;
  uploadIds: string[];
}

function TaskListItem({
  task,
  selected,
}: {
  task: TaskSummary;
  selected: boolean;
}) {
  return (
    <li>
      <Link
        className={`task-list__item ${selected ? 'active' : ''}`}
        to={`/tasks/${task.task_id}`}
        aria-current={selected ? 'page' : undefined}
      >
        <span className="task-list__title">{task.title}</span>
        <span className="task-list__meta">
          <TaskStatusLabel status={task.status} />
          <time dateTime={task.updated_at}>
            {formatTaskUpdatedAt(task.updated_at)}
          </time>
        </span>
      </Link>
    </li>
  );
}

export function TaskSidebar({
  selectedTaskId,
  uploadIds,
}: TaskSidebarProps) {
  const [createOpen, setCreateOpen] = useState(false);
  const filter = useShellStore((state) => state.taskFilter);
  const setFilter = useShellStore((state) => state.setTaskFilter);
  const taskQuery = useInfiniteQuery({
    queryKey: ['tasks'],
    queryFn: ({ pageParam }) => listTasks(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) =>
      lastPage.has_more
        ? (lastPage.next_cursor ?? undefined)
        : undefined,
  });

  const tasks =
    taskQuery.data?.pages.flatMap((page) => page.items) ?? [];
  const visibleTasks = tasks.filter((task) =>
    matchesTaskFilter(task, filter),
  );

  return (
    <>
      <Link className="shell-brand" to="/tasks">
        <span className="shell-brand-mark" aria-hidden="true">
          D
        </span>
        <span className="shell-brand-text">
          <span className="shell-brand-title">DocAgent</span>
          <span className="shell-brand-sub">文档智能工作台</span>
        </span>
      </Link>

      <div className="task-sidebar__actions">
        <Button
          type="primary"
          block
          icon={<PlusOutlined />}
          aria-label="新建任务"
          onClick={() => setCreateOpen(true)}
        >
          新建任务
        </Button>
      </div>

      <nav className="task-sidebar__body" aria-label="历史任务">
        <Segmented
          block
          className="task-sidebar__filters"
          aria-label="任务筛选"
          options={FILTER_OPTIONS}
          value={filter}
          onChange={(value) => setFilter(value as TaskFilter)}
        />

        {taskQuery.isPending ? (
          <div className="task-sidebar__loading">
            <Skeleton active paragraph={{ rows: 4 }} title={false} />
          </div>
        ) : null}

        {taskQuery.isError ? (
          <Alert
            className="task-sidebar__alert"
            type="error"
            showIcon
            message="任务列表加载失败"
            action={
              <Button
                type="text"
                size="small"
                icon={<ReloadOutlined />}
                aria-label="重新加载任务"
                onClick={() => void taskQuery.refetch()}
              />
            }
          />
        ) : null}

        {!taskQuery.isPending && !taskQuery.isError && visibleTasks.length === 0 ? (
          <div className="task-sidebar__empty">
            <strong>
              {filter === 'all' ? '暂无任务' : '当前筛选下暂无任务'}
            </strong>
            <span>
              {filter === 'all'
                ? '创建任务后会显示在这里。'
                : '可以切换筛选查看其他任务。'}
            </span>
          </div>
        ) : null}

        {visibleTasks.length > 0 ? (
          <ul className="task-list">
            {visibleTasks.map((task) => (
              <TaskListItem
                key={task.task_id}
                task={task}
                selected={task.task_id === selectedTaskId}
              />
            ))}
          </ul>
        ) : null}

        {taskQuery.hasNextPage ? (
          <Button
            className="task-sidebar__load-more"
            type="text"
            loading={taskQuery.isFetchingNextPage}
            onClick={() => void taskQuery.fetchNextPage()}
          >
            加载更多
          </Button>
        ) : null}
      </nav>

      <div className="task-sidebar__footer">
        <Link to="/privacy">隐私说明</Link>
        <span>本地处理 · 数据保存在本机</span>
      </div>

      <CreateTaskModal
        open={createOpen}
        uploadIds={uploadIds}
        onClose={() => setCreateOpen(false)}
      />
    </>
  );
}
