import { useEffect } from 'react';
import { AppProvider, useApp } from './store/useAppStore';
import { TopBar } from './components/TopBar';
import { TaskDrawer } from './components/TaskDrawer';
import { Chat } from './components/Chat';
import { Canvas } from './components/Canvas';
import { Dialogs } from './components/Dialogs';
import { Toasts } from './components/Toasts';

function Shell() {
  const { state, actions } = useApp();

  useEffect(() => {
    try { localStorage.setItem('docagent.sidebar.v1', state.sidebarOpen ? 'open' : 'closed'); } catch { /* ignore */ }
  }, [state.sidebarOpen]);

  useEffect(() => {
    const mq = window.matchMedia('(max-width: 900px)');
    const sync = () => { if (mq.matches) actions.setUi({ sidebarOpen: false }); };
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, [actions]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (state.dialog) actions.showDialog(null);
        else if (state.rightOpen) actions.setUi({ rightOpen: false });
        else if (state.sidebarOpen) actions.setUi({ sidebarOpen: false });
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [state.dialog, state.sidebarOpen, state.rightOpen, actions]);

  return (
    <div className={`shell ${state.rightOpen ? 'with-canvas' : ''}`}>
      <TopBar />
      <div className="workspace">
        {state.sidebarOpen && <TaskDrawer />}
        <Chat />
        <Canvas />
      </div>
      {state.sidebarOpen && <div className="sidebar-scrim" onClick={() => actions.setUi({ sidebarOpen: false })} />}
      <Dialogs />
      <Toasts />
    </div>
  );
}

export default function App() {
  return (
    <AppProvider>
      <Shell />
    </AppProvider>
  );
}
