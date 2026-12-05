/**
 * 安全 Markdown 渲染（Design.docx §14.4）
 * 白名单格式；所有不可信文本先转义，禁止原始 HTML / 脚本 / 事件属性 / 外部资源执行。
 */

const SAFE_URL = /^https?:\/\/[^\s<>"']+$/i;

function esc(v: string): string {
  return v.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escAttr(v: string): string {
  return esc(v).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

/** 输入必须是已转义的文本，输出仅包含白名单标签 */
function inline(text: string): string {
  let s = text;
  const codes: string[] = [];
  s = s.replace(/`([^`]+?)`/g, (_m, c: string) => {
    codes.push(`<code>${c}</code>`);
    return `\uE000C${codes.length - 1}\uE000`;
  });
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label: string, url: string) => {
    if (!SAFE_URL.test(url)) return label;
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = s.replace(/\uE000C(\d+)\uE000/g, (_m, idx: string) => codes[Number(idx)] ?? '');
  return s;
}

export function renderMarkdown(src: string): string {
  if (!src) return '';
  const lines = src.replace(/\r\n?/g, '\n').split('\n');
  const out: string[] = [];
  let i = 0;
  let para: string[] = [];

  const flushPara = () => {
    if (para.length) {
      out.push(`<p>${inline(esc(para.map((l) => l.trim()).join('\n')).replace(/\n/g, '<br/>'))}</p>`);
      para = [];
    }
  };

  while (i < lines.length) {
    const line = lines[i].trim();

    if (line.startsWith('```')) {
      flushPara();
      const lang = line.slice(3).trim();
      const buf: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        buf.push(esc(lines[i]));
        i++;
      }
      i++;
      out.push(`<pre data-lang="${escAttr(lang)}"><code>${buf.join('\n')}</code></pre>`);
      continue;
    }

    if (line.startsWith('|') && i + 1 < lines.length && /^\|[\s:|-]+\|$/.test(lines[i + 1].trim())) {
      flushPara();
      const header = splitRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        rows.push(splitRow(lines[i].trim()));
        i++;
      }
      out.push(
        `<table><thead><tr>${header.map((h) => `<th>${inline(esc(h))}</th>`).join('')}</tr></thead>` +
          `<tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${inline(esc(c))}</td>`).join('')}</tr>`).join('')}</tbody></table>`,
      );
      continue;
    }

    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      flushPara();
      const level = Math.min(heading[1].length, 3);
      out.push(`<h${level}>${inline(esc(heading[2]))}</h${level}>`);
      i++;
      continue;
    }

    if (/^(-{3,}|\*{3,}|_{3,})$/.test(line)) {
      flushPara();
      out.push('<hr/>');
      i++;
      continue;
    }

    if (line.startsWith('>')) {
      flushPara();
      const buf: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith('>')) {
        buf.push(lines[i].trim().replace(/^>\s?/, ''));
        i++;
      }
      out.push(`<blockquote>${inline(esc(buf.join(' ')))}</blockquote>`);
      continue;
    }

    if (/^([-*+]|\d+\.)\s+/.test(line)) {
      flushPara();
      const ordered = /^\d+\./.test(line);
      const items: string[] = [];
      while (i < lines.length && /^([-*+]|\d+\.)\s+/.test(lines[i].trim())) {
        items.push(inline(esc(lines[i].trim().replace(/^([-*+]|\d+\.)\s+/, ''))));
        i++;
      }
      const tag = ordered ? 'ol' : 'ul';
      out.push(`<${tag}>${items.map((it) => `<li>${it}</li>`).join('')}</${tag}>`);
      continue;
    }

    if (line === '') flushPara();
    else para.push(line);
    i++;
  }
  flushPara();
  return out.join('');
}

function splitRow(row: string): string[] {
  return row.replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
}

/** 纯文本视图：移除标记，用于 TXT 导出与预览搜索 */
export function stripMarkdown(src: string): string {
  return src
    .replace(/```[\s\S]*?```/g, (m) => m.replace(/```/g, ''))
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/^\s*[-*+]\s+/gm, '· ')
    .replace(/^\s*\d+\.\s+/gm, '')
    .replace(/^\s*>\s?/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/^\s*\|.*\|\s*$/gm, (m) => m.replace(/^\||\|$/g, '').replace(/\|/g, '\t'))
    .replace(/^\s*[-|: ]+$/gm, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}
