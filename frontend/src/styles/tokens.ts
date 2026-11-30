/**
 * 视觉令牌唯一来源（Design.md §12.3）与响应式断点（Design.md §12.7）。
 *
 * FE4 负责「主题与视觉基线」部分（tasks.md T05 协作项、§2.1 FE4 主责任务）。
 * 约束（T05 验收口径）：
 * - 字号不随视口缩放，不使用负字距；
 * - 令牌值只能在这里声明一次，`tokens.css` 与 `app/theme.ts` 都必须由本文件派生；
 * - 任何令牌变更都要同步 Design.md，并让 `tokens.test.ts` 的契约断言保持通过。
 */

export const VISUAL_TOKENS = {
  color: {
    nav: '#FFFEFB',
    primary: '#A2492A',
    primarySoft: '#F6E9E2',
    canvas: '#F5F2EA',
    surface: '#FFFEFB',
    surfaceMuted: '#EFEADE',
    text: '#1A1916',
    textMuted: '#6F6A5E',
    border: '#E4DFD3',
    success: '#3F6B4A',
    warning: '#8A6420',
    danger: '#A8452F',
  },
  radius: {
    sm: 4,
    md: 8,
  },
  space: {
    unit: 4,
  },
  font: {
    family: '"Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif',
    sizeBase: 13,
    lineHeight: 1.6,
    sizeTag: 11,
  },
  layout: {
    headerHeight: 56,
    sidebarWide: 248,
    sidebarCompact: 232,
    centerMin: 420,
    rightMin: 380,
    /** 1280px 下右栏内的最小可用内容宽度，用于约束文件名与按钮换行 */
    resultCardMin: 320,
  },
} as const;

/**
 * Design.md §12.7 响应式规则。值表示「该模式适用的最小视口宽度」。
 * 右栏在 960–1279px 转为底部抽屉；<960px 由左栏抽屉 + 中央单栏接管（T89 负责外壳）。
 */
export const RESPONSIVE_BREAKPOINTS = {
  wide: 1440,
  desktop: 1280,
  compact: 960,
  narrow: 375,
} as const;

export type PreviewPanelMode = 'three-column' | 'bottom-drawer' | 'single-column';

/** 当前视口宽度落在哪个布局模式；供预览/结果面板决定横排还是堆叠。 */
export function resolvePanelMode(viewportWidth: number): PreviewPanelMode {
  if (!Number.isFinite(viewportWidth) || viewportWidth < RESPONSIVE_BREAKPOINTS.narrow) {
    return 'single-column';
  }
  if (viewportWidth < RESPONSIVE_BREAKPOINTS.compact) return 'single-column';
  if (viewportWidth < RESPONSIVE_BREAKPOINTS.desktop) return 'bottom-drawer';
  return 'three-column';
}

/** CSS 变量名与令牌路径的映射，保证 CSS 与 TS 不会各自漂移。 */
export const CSS_VARIABLES = {
  '--color-nav': VISUAL_TOKENS.color.nav,
  '--color-primary': VISUAL_TOKENS.color.primary,
  '--color-primary-soft': VISUAL_TOKENS.color.primarySoft,
  '--color-canvas': VISUAL_TOKENS.color.canvas,
  '--color-surface': VISUAL_TOKENS.color.surface,
  '--color-surface-2': VISUAL_TOKENS.color.surfaceMuted,
  '--color-text': VISUAL_TOKENS.color.text,
  '--color-text-muted': VISUAL_TOKENS.color.textMuted,
  '--color-border': VISUAL_TOKENS.color.border,
  '--color-success': VISUAL_TOKENS.color.success,
  '--color-warning': VISUAL_TOKENS.color.warning,
  '--color-danger': VISUAL_TOKENS.color.danger,
  '--radius-sm': `${VISUAL_TOKENS.radius.sm}px`,
  '--radius-md': `${VISUAL_TOKENS.radius.md}px`,
  '--space-unit': `${VISUAL_TOKENS.space.unit}px`,
  '--font-sans': VISUAL_TOKENS.font.family,
  '--header-h': `${VISUAL_TOKENS.layout.headerHeight}px`,
  '--sidebar-w': `${VISUAL_TOKENS.layout.sidebarWide}px`,
} as const;
