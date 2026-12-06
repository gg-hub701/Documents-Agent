const MACHINE_CODE = /^[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*$/;

/** 机器码（DOCX_UNSUPPORTED_OBJECT 之类）不直接展示给用户。 */
export function isMachineCode(value: string): boolean {
  return MACHINE_CODE.test(value.trim());
}

export function friendlyWarning(value: string): string {
  return isMachineCode(value) ? '文档里有部分内容暂不支持处理' : value;
}

/** 把一句话里的机器码替换成可读说法，例如「提示：DOCX_UNSUPPORTED_OBJECT」。 */
export function humanizeCodes(value: string): string {
  return value.replace(/[A-Z][A-Z0-9_]*(?:\.[A-Z0-9_]+)*/g, (code) =>
    isMachineCode(code) ? '部分内容暂不支持处理' : code,
  );
}
