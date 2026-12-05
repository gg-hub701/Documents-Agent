import type { ReactNode } from 'react';
import { Layout } from 'antd';
import '../styles/shell.css';

export interface AppShellProps {
  sidebar: ReactNode;
  topbar: ReactNode;
  center: ReactNode;
  canvas: ReactNode;
  canvasOpen: boolean;
}

/**
 * 纸面工作台外壳：左侧常驻任务栏 + 单列对话 + 按需滑入的结果画布。
 *
 * 只负责布局与视觉令牌，不持有业务状态、不产生任何模拟数据。
 * 画布关闭时仍然挂载（隐藏而非卸载），保证结果面板的选择与滚动位置不丢失。
 */
export function AppShell({
  sidebar,
  topbar,
  center,
  canvas,
  canvasOpen,
}: AppShellProps) {
  return (
    <Layout className="app-shell" hasSider>
      <aside className="sidebar" aria-label="任务侧栏">
        {sidebar}
      </aside>
      <div className="workspace">
        <header className="topbar">{topbar}</header>
        <div
          className={
            canvasOpen
              ? 'workspace-body workspace-body--canvas'
              : 'workspace-body'
          }
        >
          <main className="center-panel">{center}</main>
          <aside
            className={canvasOpen ? 'canvas' : 'canvas canvas--closed'}
            aria-label="结果与验证"
            aria-hidden={canvasOpen ? undefined : true}
          >
            {canvas}
          </aside>
        </div>
      </div>
    </Layout>
  );
}
