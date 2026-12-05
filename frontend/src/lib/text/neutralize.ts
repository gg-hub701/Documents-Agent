/**
 * 展示层统一收敛“警告”字样。
 *
 * 产品要求前端不出现“警告”文本；这里只处理展示文案，不改变后端状态值。
 */
export function withoutWarningWording(text: string): string {
  return text.replace(/警告/g, '提示');
}
