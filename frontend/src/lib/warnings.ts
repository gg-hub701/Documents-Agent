const CODE_PATTERN = '[A-Z][A-Z0-9]*(?:[._][A-Z0-9]+)+';
const MACHINE_CODE = new RegExp(`^(${CODE_PATTERN})(?::(.*))?$`);
const EMBEDDED_CODE = new RegExp(`(${CODE_PATTERN})(?::[^\\s；，。;]+)?`, 'g');
const FRIENDLY_CODES: Record<string, string> = {
  DOCX_UNSUPPORTED_OBJECT: '文档里有部分内容暂不支持处理',
  NO_TEXT_PAGE: '页面中没有可提取的文本',
  PDF_OCR_LOW_CONFIDENCE: 'OCR 识别置信度较低',
  PDF_OCR_UNAVAILABLE: 'OCR 暂时不可用',
  PDF_OCR_APPLIED: '已应用 OCR',
};
const DEFAULT_FRIENDLY = '部分内容暂不支持处理';

/** 机器码（DOCX_UNSUPPORTED_OBJECT 之类）不直接展示给用户。 */
export function isMachineCode(value: string): boolean {
  return MACHINE_CODE.test(value.trim());
}

export function friendlyWarning(value: string): string {
  const matched = MACHINE_CODE.exec(value.trim());
  if (!matched) return value;

  const code = matched[1];
  const payload = matched[2] ?? '';
  const label = FRIENDLY_CODES[code] ?? DEFAULT_FRIENDLY;
  if (!payload) return label;
  if (code === 'NO_TEXT_PAGE' || code.startsWith('PDF_OCR_')) {
    return `${label}（第 ${payload} 页）`;
  }
  return `${label}（${payload}）`;
}

/** 把一句话里的机器码替换成可读说法，例如「提示：DOCX_UNSUPPORTED_OBJECT」。 */
export function humanizeCodes(value: string): string {
  return value.replace(EMBEDDED_CODE, (code) =>
    isMachineCode(code) ? friendlyWarning(code) : code,
  );
}
