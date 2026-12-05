import { useMemo } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { formatRelative } from '../lib/format';

export function TaskDrawer() {
  const { state, actions } = useApp();
  const q = state.search.trim().toLowerCase();

  const list = useMemo(() => {
    const sorted = [...state.sessions].sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    if (!q) return sorted;
    return sorted.filter((s) =>
      s.title.toLowerCase().includes(q) ||
      s.messages.some((m) => m.content.toLowerCase().includes(q)) ||
      s.artifacts.some((a) => a.label.toLowerCase().includes(q)));
  }, [state.sessions, q]);

  return (
    <aside className="sidebar" aria-label="任务列表">
      <div className="sidebar-head">
        <span className="sidebar-title">任务</span>
        <span className="sidebar-count">{list.length}</span>
        <span className="spacer" />
        <button className="icon-btn" title="新建任务" aria-label="新建任务" onClick={() => actions.newSession()}>
          <Icon name="plus" size={16} />
        </button>
        <button className="icon-btn" title="收起任务栏" aria-label="收起任务栏" onClick={() => actions.setUi({ sidebarOpen: false })}>
          <Icon name="panel" size={16} />
        </button>
      </div>

      <label className="sidebar-search">
        <Icon name="search" size={14} />
        <input
          value={state.search}
          onChange={(e) => actions.setUi({ search: e.target.value })}
          placeholder="搜索任务或对话"
          aria-label="搜索任务"
        />
        {state.search && (
          <button className="icon-btn" style={{ width: 22, height: 22 }} onClick={() => actions.setUi({ search: '' })} aria-label="清除">
            <Icon name="close" size={12} />
          </button>
        )}
      </label>

      <div className="sidebar-list">
        {list.length === 0 && (
          <div className="sidebar-empty">{q ? '没有匹配的任务' : '还没有任务。说一句话，就能开始。'}</div>
        )}
        {list.map((s) => (
          <div
            key={s.id}
            role="button"
            tabIndex={0}
            className={`task-row ${s.id === state.activeId ? 'active' : ''}`}
            onClick={() => actions.selectSession(s.id)}
            onKeyDown={(e) => { if (e.key === 'Enter') actions.selectSession(s.id); }}
          >
            <span className="task-row-title">
              <span className="task-row-name">{s.title}</span>
              <span className="task-row-time">{formatRelative(s.updated_at)}</span>
            </span>
            <button
              className="task-row-del"
              title="删除任务"
              aria-label="删除任务"
              onClick={(e) => { e.stopPropagation(); actions.showDialog('delete', s.id); }}
            >
              <Icon name="trash" size={13} />
            </button>
          </div>
        ))}
      </div>

      <div className="sidebar-foot">
        <span className={state.connection === 'connected' ? 'dot dot-success' : 'dot dot-danger'} />
        <button onClick={actions.toggleMode} title="切换服务模式">
          {state.connection === 'connected' ? '后端已连接' : '后端离线'}
        </button>
        <span className="spacer" />
        <button onClick={() => actions.showDialog('help')}>说明</button>
        <span>v0.1.0</span>
      </div>
    </aside>
  );
}
