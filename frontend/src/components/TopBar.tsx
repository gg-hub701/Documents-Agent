import { useState } from 'react';
import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';
import { useDismiss } from '../lib/ui';
import { taskStatusTone } from '../lib/format';
import { isDeliverableArtifact } from '../lib/artifacts';

const DOT: Record<string, string> = {
  success: 'dot dot-success', warning: 'dot dot-warning', error: 'dot dot-danger',
  info: 'dot dot-accent', running: 'dot dot-live', neutral: 'dot',
};

export function TopBar() {
  const { state, active, actions } = useApp();
  const [menu, setMenu] = useState(false);
  const menuRef = useDismiss(menu, () => setMenu(false));

  const running = state.streaming;
  const dot = running || state.connection === 'reconnecting'
    ? 'dot dot-live'
    : DOT[active ? taskStatusTone(active.status) : 'neutral'];

  return (
    <header className="topbar">
      <button className="brand" onClick={() => actions.newSession()} title="新建任务">
        <span className="brand-glyph"><Icon name="logo" size={15} stroke={1.5} /></span>
        <span className="brand-name">DocAgent</span>
      </button>

      <span className="topbar-sep" />

      <button className="task-crumb" onClick={() => actions.setUi({ sidebarOpen: !state.sidebarOpen })} title="切换任务列表">
        <span className={dot} />
        <span className="task-crumb-title">{active?.title ?? '新任务'}</span>
        <Icon name="chevron-down" size={13} className="chev" />
      </button>

      <div className="topbar-right">
        <button className="icon-btn" onClick={() => actions.newSession()} title="新建任务" aria-label="新建任务">
          <Icon name="plus" size={17} />
        </button>
        <button
          className={`icon-btn ${state.sidebarOpen ? 'on' : ''}`}
          onClick={() => actions.setUi({ sidebarOpen: !state.sidebarOpen })}
          title={state.sidebarOpen ? '收起任务栏' : '展开任务栏'}
          aria-label="任务列表"
        >
          <Icon name="history" size={17} />
        </button>
        {active && active.artifacts.some(isDeliverableArtifact) && (
          <button
            className={`icon-btn ${state.rightOpen ? 'on' : ''}`}
            onClick={() => actions.setUi({ rightOpen: !state.rightOpen })}
            title={state.rightOpen ? '收起结果' : '查看结果'}
            aria-label="查看结果"
          >
            <Icon name="panel" size={17} />
          </button>
        )}
        <div className="menu-wrap" ref={menuRef}>
          <button className="icon-btn" onClick={() => setMenu((v) => !v)} title="更多" aria-label="更多" aria-expanded={menu}>
            <Icon name="more" size={17} stroke={2.2} />
          </button>
          {menu && (
            <div className="menu" role="menu">
              <div className="menu-label">
                {state.connection === 'connected' ? '后端已连接' : state.connection === 'reconnecting' ? '正在重连' : '后端离线'}
              </div>
              <button className="menu-item" role="menuitem" onClick={() => { setMenu(false); actions.showDialog('share'); }}>
                <Icon name="share" size={15} /> 分享结果
              </button>
              <button className="menu-item" role="menuitem" onClick={() => { setMenu(false); actions.showDialog('export'); }}>
                <Icon name="download" size={15} /> 导出报告
              </button>
              <div className="menu-sep" />
              <button className="menu-item" role="menuitem" onClick={() => { setMenu(false); actions.showDialog('help'); }}>
                <Icon name="shield" size={15} /> 隐私与使用说明
              </button>
              {active && (
                <>
                  <div className="menu-sep" />
                  <button
                    className="menu-item danger" role="menuitem"
                    onClick={() => { setMenu(false); actions.showDialog('delete', active.id); }}
                  >
                    <Icon name="trash" size={15} /> 删除当前任务
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
