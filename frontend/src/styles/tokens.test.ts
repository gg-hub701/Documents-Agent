import { readFileSync } from 'node:fs';

import { describe, expect, it } from 'vitest';

import {
  CSS_VARIABLES,
  RESPONSIVE_BREAKPOINTS,
  VISUAL_TOKENS,
  resolvePanelMode,
} from './tokens';

// 直接读源文件而不是 `?raw` 导入：样式表在测试环境里不做 CSS 处理，
// 这里要断言的是"文件里真实写了什么"，不能被构建管线抹平。
const tokensCss = readFileSync(new URL('./tokens.css', import.meta.url), 'utf8');
const shellCss = readFileSync(new URL('./shell.css', import.meta.url), 'utf8');
const paperCss = readFileSync(new URL('./paper.css', import.meta.url), 'utf8');

function declaredVariables(css: string): Record<string, string> {
  const result: Record<string, string> = {};
  const declaration = /(--[a-z0-9-]+)\s*:\s*([^;]+);/gi;
  let match = declaration.exec(css);
  while (match !== null) {
    if (!(match[1] in result)) {
      result[match[1]] = match[2].trim().replace(/\s+/g, ' ').toLowerCase();
    }
    match = declaration.exec(css);
  }
  return result;
}

const tokensDeclared = declaredVariables(tokensCss);
const shellDeclared = declaredVariables(shellCss);

describe('视觉令牌（Design.md §12.3）', () => {
  it('tokens.css 与 tokens.ts 的每个令牌完全一致', () => {
    const mismatched: string[] = [];
    for (const [variable, expected] of Object.entries(CSS_VARIABLES)) {
      const actual = tokensDeclared[variable];
      if (actual !== expected.toLowerCase().replace(/\s+/g, ' ')) {
        mismatched.push(`${variable}: css=${String(actual)} ts=${expected}`);
      }
    }
    expect(mismatched).toEqual([]);
  });

  it('三栏外壳 shell.css 不得自行定义不同的令牌值', () => {
    const conflicts: string[] = [];
    for (const [variable, value] of Object.entries(tokensDeclared)) {
      const shellValue = shellDeclared[variable];
      if (shellValue !== undefined && shellValue !== value) {
        conflicts.push(`${variable}: tokens=${value} shell=${shellValue}`);
      }
    }
    expect(conflicts).toEqual([]);
  });

  it('不出现随视口缩放的字号或负字距', () => {
    const offenders: string[] = [];
    for (const [name, css] of [
      ['tokens.css', tokensCss],
      ['shell.css', shellCss],
    ] as const) {
      if (/font-size\s*:\s*[^;]*\b\d*\.?\d+vw\b/i.test(css)) {
        offenders.push(`${name}: font-size 使用 vw`);
      }
      if (/letter-spacing\s*:\s*-\s*[\d.]/i.test(css)) {
        offenders.push(`${name}: letter-spacing 为负值`);
      }
      if (/font-size\s*:\s*[^;]*calc\([^)]*vw/i.test(css)) {
        offenders.push(`${name}: font-size 使用 vw 参与 calc`);
      }
    }
    expect(offenders).toEqual([]);
  });
});

describe('响应式断点（Design.md §12.7）', () => {
  it('新建任务欢迎区内容超出时从顶部滚动，不得居中裁切', () => {
    const welcomeRule = /\.panel-content:has\(>\s*\.center-welcome\)\s*\{([^}]*)\}/.exec(paperCss);
    expect(welcomeRule).not.toBeNull();
    expect(welcomeRule?.[1]).not.toMatch(/align-items\s*:\s*center/);
    expect(welcomeRule?.[1]).not.toMatch(/justify-content\s*:\s*center/);
  });

  it('960-1279px 结果抽屉覆盖中栏底部时，欢迎区底部预留抽屉高度', () => {
    const mediaBlock = /@media \(max-width: 1279px\)\s*\{\s*\.panel-content:has\(>\s*\.center-welcome\)\s*\{([^}]*)\}/.exec(paperCss);
    expect(mediaBlock).not.toBeNull();
    expect(mediaBlock?.[1]).toMatch(/padding-bottom\s*:\s*calc\(\s*62vh/);
  });

  it('960-1279px 欢迎区覆盖规则必须位于基础规则之后，否则同特异性规则会覆盖它', () => {
    // 行尾可能是 CRLF 或 LF，因此用正则而不是精确子串定位
    const baseStatement = paperCss.search(/\.center-welcome__statement\s*\{/);
    const compactMedia = paperCss.search(/@media\s*\(max-width:\s*1279px\)\s*\{\s*\.panel-content:has\(>\s*\.center-welcome\)/);
    expect(baseStatement).toBeGreaterThan(-1);
    expect(compactMedia).toBeGreaterThan(baseStatement);
  });

  it('断点值与设计文档一致', () => {
    expect(RESPONSIVE_BREAKPOINTS).toEqual({
      wide: 1440,
      desktop: 1280,
      compact: 960,
      narrow: 375,
    });
    expect(VISUAL_TOKENS.layout).toMatchObject({
      centerMin: 420,
      rightMin: 380,
      sidebarWide: 248,
      sidebarCompact: 232,
    });
  });

  it('按视口宽度解析面板模式', () => {
    expect(resolvePanelMode(1440)).toBe('three-column');
    expect(resolvePanelMode(1280)).toBe('three-column');
    expect(resolvePanelMode(1279)).toBe('bottom-drawer');
    expect(resolvePanelMode(960)).toBe('bottom-drawer');
    expect(resolvePanelMode(959)).toBe('single-column');
    expect(resolvePanelMode(375)).toBe('single-column');
  });
});
