import type { CSSProperties } from 'react';

/** 线性图标：24×24，1.6 描边，圆角端点。只保留界面真正用到的形状。 */
const P = {
  logo: 'M6.5 3.5h7L18 8v12.5H6.5zM13.2 3.6V8h4.6',
  plus: 'M12 5.5v13M5.5 12h13',
  minus: 'M5.5 12h13',
  check: 'M4.5 12.5l5 5 10-11',
  close: 'M6 6l12 12M18 6L6 18',
  search: 'M11 4.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM19.8 19.8l-3.7-3.7',
  history: 'M3.6 12a8.4 8.4 0 1 0 2.5-6M3.6 4.2V9h4.8M12 7.6V12l3 1.9',
  more: 'M5.2 12h.01M12 12h.01M18.8 12h.01',
  'chevron-down': 'M6.5 9.5l5.5 5.5 5.5-5.5',
  'chevron-left': 'M14.5 6l-6 6 6 6',
  'chevron-right': 'M9.5 6l6 6-6 6',
  'arrow-right': 'M4.5 12h14M13 6.5l5.5 5.5-5.5 5.5',
  'arrow-up-right': 'M7.5 16.5l9-9M9 7.5h7.5V15',
  send: 'M12 19V5.5M6 11.5L12 5.5l6 6',
  paperclip: 'M19 11.5l-7.4 7.4a4.2 4.2 0 0 1-6-6l7.5-7.5a2.8 2.8 0 0 1 4 4l-7.5 7.5a1.4 1.4 0 0 1-2-2l6.8-6.8',
  download: 'M12 4.5v10.5M7.5 11.5L12 16l4.5-4.5M5 19.5h14',
  upload: 'M12 15.5V5M7.5 9.5L12 5l4.5 4.5M5 19.5h14',
  copy: 'M9 9h9.5v11.5H9zM15.5 6.5v-2H4v10h2.5',
  refresh: 'M20 12a8 8 0 1 1-2.4-5.7M20 4v4.6h-4.6',
  share: 'M12 15.5V4M8 7.5L12 4l4 3.5M5.5 13v6.5h13V13',
  trash: 'M4.5 7h15M9.5 7V4.5h5V7M6.5 7l.8 12.5h9.4L17.5 7M10 11v5M14 11v5',
  external: 'M14 4h6v6M20 4l-9.5 9.5M18 14v5.5H4.5V5.5H10',
  eye: 'M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12zM12 9a3 3 0 1 1 0 6 3 3 0 0 1 0-6z',
  alert: 'M12 4L20.5 19.5H3.5zM12 10v4M12 16.6v.1',
  info: 'M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 11v5.5M12 7.8v.1',
  clock: 'M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 7.5V12l3 2',
  sparkle: 'M12 3.5l1.8 5.2 5.2 1.8-5.2 1.8L12 17.5l-1.8-5.2L5 10.5l5.2-1.8zM18.5 16.5l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z',
  stop: 'M7.5 7.5h9v9h-9z',
  file: 'M13.5 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8.5zM13.5 3.5V8.5h5',
  list: 'M4.5 7h15M4.5 12h15M4.5 17h9',
  code: 'M9 7.5L4.5 12 9 16.5M15 7.5l4.5 4.5-4.5 4.5',
  image: 'M4.5 5.5h15v13h-15zM4.5 15l4-4 3.5 3.5 3-3 4.5 4.5M9.5 9.7v.1',
  table: 'M4.5 5.5h15v13h-15zM4.5 10.5h15M4.5 15h15M10 5.5v13M15 5.5v13',
  printer: 'M7 9V4.5h10V9M7 17.5H5.5a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1h13a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H17M7 14h10v5.5H7z',
  folder: 'M3.5 7.5h6l1.8 2h9.2v9a1.5 1.5 0 0 1-1.5 1.5h-14A1.5 1.5 0 0 1 3.5 18.5z',
  link: 'M10 13.5a3.5 3.5 0 0 0 5 0l2.5-2.5a3.5 3.5 0 0 0-5-5L11 7.5M14 10.5a3.5 3.5 0 0 0-5 0L6.5 13a3.5 3.5 0 0 0 5 5l1.5-1.5',
  lock: 'M6.5 10.5h11V20h-11zM9 10.5V7.8a3 3 0 0 1 6 0v2.7',
  calendar: 'M4.5 6.5h15V20h-15zM4.5 11h15M8.5 4v4M15.5 4v4',
  shield: 'M12 3.5l7 2.6v5.4c0 4.3-2.9 7.5-7 9-4.1-1.5-7-4.7-7-9V6.1zM9 12l2 2 4-4',
  menu: 'M4.5 7h15M4.5 12h15M4.5 17h15',
  panel: 'M4.5 5.5h15v13h-15zM14 5.5v13',
  doc: 'M6.5 3.5h7L18 8v12.5H6.5zM9.5 12h5M9.5 15.5h5',
  zigzag: 'M4 15l4-6 4 4 4-7 4 5',
  brain: 'M9 5.5a3 3 0 0 0-3 3 2.6 2.6 0 0 0-1 5 3 3 0 0 0 3 4.5M15 5.5a3 3 0 0 1 3 3 2.6 2.6 0 0 1 1 5 3 3 0 0 1-3 4.5M9 5.5v13M15 5.5v13M9 12h6',
} as const;

export type IconName = keyof typeof P;

export function Icon({
  name, size = 16, stroke = 1.6, className, style, solid,
}: {
  name: IconName; size?: number; stroke?: number; className?: string; style?: CSSProperties; solid?: boolean;
}) {
  return (
    <svg
      className={className ? `icon ${className}` : 'icon'}
      width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth={stroke} strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true" focusable="false" style={style}
    >
      <path d={P[name]} fill={solid ? 'currentColor' : 'none'} stroke={solid ? 'none' : 'currentColor'} />
    </svg>
  );
}
