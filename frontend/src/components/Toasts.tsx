import { Icon } from './Icon';
import { useApp } from '../store/useAppStore';

export function Toasts() {
  const { state } = useApp();
  if (!state.toasts.length) return null;

  return (
    <div className="toasts" role="status" aria-live="polite">
      {state.toasts.map((t) => (
        <div className={`toast ${t.kind}`} key={t.id}>
          <Icon name={t.kind === 'success' ? 'check' : t.kind === 'error' ? 'alert' : 'info'} size={13} />
          <span>{t.text}</span>
        </div>
      ))}
    </div>
  );
}
