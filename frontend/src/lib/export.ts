import type { Session, ExportFormat, Artifact } from '../types';
import { safeFileName, escapeHtml, formatBytes, JOB_STATUS_LABEL, JOB_TYPE_LABEL } from './format';
import { stripMarkdown, renderMarkdown } from './markdown';
import {
  artifactDownloadUrl,
  taskArchiveUrl,
} from '../api/client';
import { isDeliverableArtifact } from './artifacts';

/* ---------- 下载 ---------- */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

function textBlob(text: string, mime: string): Blob {
  return new Blob([text], { type: mime });
}

/* ---------- 导出内容构建 ---------- */
export interface ReportData {
  title: string;
  instruction: string;
  summary: string;
  jobs: { id: string; type: string; goal: string; status: string; format: string; tools: number; checks: string }[];
  artifacts: { name: string; format: string; size: string; job: string; hash: string }[];
  timeline: { time: string; type: string; message: string }[];
}

export function buildReport(session: Session): ReportData {
  const firstUser = session.messages.find((m) => m.role === 'user');
  const lastAssistant = [...session.messages].reverse().find((m) => m.role === 'assistant');
  return {
    title: session.title,
    instruction: firstUser?.content ?? '',
    summary: lastAssistant?.content ?? '',
    jobs: session.jobs.map((j) => ({
      id: j.job_id,
      type: JOB_TYPE_LABEL[j.job_type],
      goal: j.goal,
      status: JOB_STATUS_LABEL[j.status],
      format: j.target_format ?? '—',
      tools: j.tools.length,
      checks: j.validations.map((v) => `${v.label}:${v.status}`).join('; ') || '—',
    })),
    artifacts: session.artifacts.map((a) => ({
      name: a.label,
      format: a.format,
      size: formatBytes(a.size_bytes),
      job: a.job_id,
      hash: a.sha256.slice(0, 16),
    })),
    timeline: session.messages.flatMap((m) =>
      (m.timeline ?? []).map((t) => ({ time: t.timestamp, type: t.type, message: t.message })),
    ),
  };
}

export function reportToMarkdown(r: ReportData): string {
  const lines: string[] = [
    `# ${r.title}`,
    '',
    `> 由 DocAgent 导出 · ${new Date().toLocaleString('zh-CN')}`,
    '',
  ];
  if (r.instruction) lines.push('## 用户指令', '', r.instruction, '');
  if (r.summary) lines.push('## 处理结果', '', r.summary, '');
  if (r.jobs.length) {
    lines.push('## 任务执行计划', '', '| Job | 类型 | 目标 | 状态 | 输出格式 | 工具数 | 验证 |', '| --- | --- | --- | --- | --- | --- | --- |');
    r.jobs.forEach((j) => lines.push(`| ${j.id} | ${j.type} | ${j.goal} | ${j.status} | ${j.format} | ${j.tools} | ${j.checks} |`));
    lines.push('');
  }
  if (r.artifacts.length) {
    lines.push('## 结果文件', '', '| 文件 | 格式 | 大小 | 来源 Job | SHA-256(前16) |', '| --- | --- | --- | --- | --- |');
    r.artifacts.forEach((a) => lines.push(`| ${a.name} | ${a.format} | ${a.size} | ${a.job} | ${a.hash} |`));
    lines.push('');
  }
  if (r.timeline.length) {
    lines.push('## 执行事件', '');
    r.timeline.forEach((t) => lines.push(`- \`${t.type}\` ${t.message}`));
    lines.push('');
  }
  return lines.join('\n');
}

export function formatToText(session: Session, fmt: 'txt' | 'csv'): string {
  const r = buildReport(session);
  if (fmt === 'txt') return stripMarkdown(reportToMarkdown(r));
  const rows = [['类别', '名称', '状态/格式', '备注']];
  r.jobs.forEach((j) => rows.push(['Job', j.goal, j.status, `${j.type} / ${j.format}`]));
  r.artifacts.forEach((a) => rows.push(['产物', a.name, a.format, `${a.size} / ${a.hash}`]));
  r.timeline.forEach((t) => rows.push(['事件', t.type, '', t.message]));
  return '\uFEFF' + rows.map((row) => row.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(',')).join('\r\n');
}

/* ---------- 极简 XLSX 生成器（OOXML + ZIP store，零运行时依赖） ---------- */
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();

function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < bytes.length; i++) c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

export function zipStore(files: { name: string; data: Uint8Array }[]): Blob {
  const enc = new TextEncoder();
  const parts: Uint8Array[] = [];
  const central: Uint8Array[] = [];
  let offset = 0;

  for (const f of files) {
    const name = enc.encode(f.name);
    const crc = crc32(f.data);
    const local = new Uint8Array(30 + name.length);
    const lv = new DataView(local.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(4, 20, true);
    lv.setUint16(6, 0, true);
    lv.setUint16(8, 0, true);
    lv.setUint16(10, 0, true);
    lv.setUint16(12, 0, true);
    lv.setUint32(14, crc, true);
    lv.setUint32(18, f.data.length, true);
    lv.setUint32(22, f.data.length, true);
    lv.setUint16(26, name.length, true);
    lv.setUint16(28, 0, true);
    local.set(name, 30);
    parts.push(local, f.data);

    const cd = new Uint8Array(46 + name.length);
    const cv = new DataView(cd.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint16(8, 0, true);
    cv.setUint16(10, 0, true);
    cv.setUint16(12, 0, true);
    cv.setUint16(14, 0, true);
    cv.setUint32(16, crc, true);
    cv.setUint32(20, f.data.length, true);
    cv.setUint32(24, f.data.length, true);
    cv.setUint16(28, name.length, true);
    cv.setUint16(30, 0, true);
    cv.setUint16(32, 0, true);
    cv.setUint16(34, 0, true);
    cv.setUint16(36, 0, true);
    cv.setUint32(38, 0, true);
    cv.setUint32(42, offset, true);
    cd.set(name, 46);
    central.push(cd);

    offset += local.length + f.data.length;
  }

  const cdSize = central.reduce((s, c) => s + c.length, 0);
  const eocd = new Uint8Array(22);
  const ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(8, files.length, true);
  ev.setUint16(10, files.length, true);
  ev.setUint32(12, cdSize, true);
  ev.setUint32(16, offset, true);

  return new Blob([...parts, ...central, eocd] as BlobPart[], {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  });
}

function xesc(v: string): string {
  return v.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function colName(n: number): string {
  let s = '';
  let i = n + 1;
  while (i > 0) {
    const m = (i - 1) % 26;
    s = String.fromCharCode(65 + m) + s;
    i = Math.floor((i - 1) / 26);
  }
  return s;
}

function sheetXml(rows: string[][]): string {
  const body = rows
    .map((row, ri) => {
      const cells = row
        .map((val, ci) => {
          const ref = `${colName(ci)}${ri + 1}`;
          const numeric = val !== '' && /^-?\d+(\.\d+)?$/.test(val) && val.length < 15;
          return numeric
            ? `<c r="${ref}"><v>${val}</v></c>`
            : `<c r="${ref}" t="inlineStr"><is><t xml:space="preserve">${xesc(val)}</t></is></c>`;
        })
        .join('');
      return `<row r="${ri + 1}">${cells}</row>`;
    })
    .join('');
  return `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>${body}</sheetData></worksheet>`;
}

function buildXlsx(sheets: { name: string; rows: string[][] }[]): Blob {
  const enc = new TextEncoder();
  const files: { name: string; data: Uint8Array }[] = [];
  const types = [
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
    '<Default Extension="xml" ContentType="application/xml"/>',
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ...sheets.map((_, i) => `<Override PartName="/xl/worksheets/sheet${i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`),
    '</Types>',
  ].join('');
  files.push({ name: '[Content_Types].xml', data: enc.encode(types) });

  const rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>';
  files.push({ name: '_rels/.rels', data: enc.encode(rels) });

  const wb = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>${sheets
    .map((s, i) => `<sheet name="${xesc(s.name)}" sheetId="${i + 1}" r:id="rId${i + 1}"/>`)
    .join('')}</sheets></workbook>`;
  files.push({ name: 'xl/workbook.xml', data: enc.encode(wb) });

  const wbRels = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">${sheets
    .map((_, i) => `<Relationship Id="rId${i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet${i + 1}.xml"/>`)
    .join('')}</Relationships>`;
  files.push({ name: 'xl/_rels/workbook.xml.rels', data: enc.encode(wbRels) });

  sheets.forEach((s, i) => {
    files.push({ name: `xl/worksheets/sheet${i + 1}.xml`, data: enc.encode(sheetXml(s.rows)) });
  });
  return zipStore(files);
}

export function xlsxFromRows(rows: string[][], sheetName = '数据'): Blob {
  return buildXlsx([{ name: sheetName, rows }]);
}

/* ---------- PDF：打印视图（保留中文，浏览器另存为 PDF） ---------- */
function openPrintDocument(title: string, bodyHtml: string): void {
  let host = document.getElementById('print-root');
  if (!host) {
    host = document.createElement('div');
    host.id = 'print-root';
    document.body.appendChild(host);
  }
  host.innerHTML = `<div class="print-doc"><h1>${escapeHtml(title)}</h1><div class="print-meta">DocAgent · ${new Date().toLocaleString('zh-CN')}</div>${bodyHtml}</div>`;
  requestAnimationFrame(() => setTimeout(() => window.print(), 60));
}

export function printArtifact(art: Artifact): void {
  openPrintDocument(art.label.replace(/\.[^.]+$/, ''), renderMarkdown(art.content ?? `# ${art.label}`));
}

export function printReport(session: Session): void {
  const r = buildReport(session);
  const jobsTable = r.jobs.length
    ? `<h2>任务执行计划</h2><table><thead><tr><th>Job</th><th>类型</th><th>目标</th><th>状态</th><th>格式</th></tr></thead><tbody>${r.jobs
        .map((j) => `<tr><td>${escapeHtml(j.id)}</td><td>${escapeHtml(j.type)}</td><td>${escapeHtml(j.goal)}</td><td>${escapeHtml(j.status)}</td><td>${escapeHtml(j.format)}</td></tr>`)
        .join('')}</tbody></table>`
    : '';
  const artifactsTable = r.artifacts.length
    ? `<h2>结果文件</h2><table><thead><tr><th>文件</th><th>格式</th><th>大小</th><th>校验</th></tr></thead><tbody>${r.artifacts
        .map((a) => `<tr><td>${escapeHtml(a.name)}</td><td>${escapeHtml(a.format)}</td><td>${escapeHtml(a.size)}</td><td>${escapeHtml(a.hash)}</td></tr>`)
        .join('')}</tbody></table>`
    : '';
  const body = `${r.instruction ? `<h2>用户指令</h2><p>${escapeHtml(r.instruction)}</p>` : ''}<h2>处理结果</h2>${renderMarkdown(r.summary) || '<p>暂无结果</p>'}${jobsTable}${artifactsTable}`;
  openPrintDocument(r.title, body);
}

function triggerDownload(url: string, filename: string): void {
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/* ---------- 统一入口 ---------- */
export function exportSession(session: Session, format: ExportFormat): void {
  const base = safeFileName(session.title);
  const r = buildReport(session);
  switch (format) {
    case 'md':
      downloadBlob(textBlob(reportToMarkdown(r), 'text/markdown;charset=utf-8'), `${base}.md`);
      break;
    case 'txt':
      downloadBlob(textBlob('\uFEFF' + formatToText(session, 'txt'), 'text/plain;charset=utf-8'), `${base}.txt`);
      break;
    case 'csv':
      downloadBlob(textBlob(formatToText(session, 'csv'), 'text/csv;charset=utf-8'), `${base}.csv`);
      break;
    case 'xlsx': {
      const summary = [
        ['项目', '内容'],
        ['任务标题', r.title],
        ['用户指令', r.instruction],
        ['处理结果', stripMarkdown(r.summary)],
      ];
      const jobs: string[][] = [
        ['Job ID', '类型', '目标', '状态', '输出格式', '工具调用数', '验证结果'],
        ...r.jobs.map((j) => [j.id, j.type, j.goal, j.status, j.format, String(j.tools), j.checks]),
      ];
      const artifacts: string[][] = [
        ['文件名', '格式', '大小', '来源 Job', 'SHA-256(前16位)'],
        ...r.artifacts.map((a) => [a.name, a.format, a.size, a.job, a.hash]),
      ];
      const events: string[][] = [
        ['时间', '事件类型', '摘要'],
        ...r.timeline.map((t) => [t.time, t.type, t.message]),
      ];
      downloadBlob(buildXlsx([
        { name: '执行摘要', rows: summary },
        { name: '任务计划', rows: jobs },
        { name: '结果文件', rows: artifacts },
        { name: '执行事件', rows: events },
      ]), `${base}.xlsx`);
      break;
    }
    case 'pdf':
      printReport(session);
      break;
  }
}

/** 批量下载：真实后端用 /tasks/{id}/archive 打包，本地未创建的任务回退到前端打包 */
export function downloadArtifactsZip(session: Session): number {
  const allowed = session.artifacts.filter(isDeliverableArtifact);
  if (!allowed.length) return 0;
  if (!session.id.startsWith('local-')) {
    triggerDownload(taskArchiveUrl(session.id), `${safeFileName(session.title)}_归档.zip`);
    return allowed.length;
  }
  downloadBlob(
    new Blob([zipStore(allowed.map((a, i) => ({
      name: `${String(i + 1).padStart(2, '0')}-${safeFileName(a.label)}`,
      data: new TextEncoder().encode(a.content ?? ''),
    })))] as BlobPart[], { type: 'application/zip' }),
    `${safeFileName(session.title)}_结果包.zip`,
  );
  return allowed.length;
}

/** 导出单个产物内容（由结果区下载按钮触发） */
export function downloadArtifactContent(name: string, format: string, content: string): void {
  const mimeMap: Record<string, string> = {
    md: 'text/markdown;charset=utf-8',
    txt: 'text/plain;charset=utf-8',
    csv: 'text/csv;charset=utf-8',
    pdf: 'application/pdf',
  };
  downloadBlob(textBlob(content, mimeMap[format] ?? 'text/plain;charset=utf-8'), safeFileName(name));
}

/** 结果区单文件下载：直接走后端下载地址 */
export function downloadArtifactFile(art: Artifact): string | null {
  if (!art.artifact_id) return null;
  triggerDownload(artifactDownloadUrl(art.artifact_id), art.label);
  return art.label;
}
