/**
 * T67 模板诊断、字段映射与缺数据提示的适配类型与纯逻辑（不依赖 UI 宿主）。
 *
 * 字段口径对齐后端：
 * - 诊断：`app/templates/diagnostics.py` 的 `TemplateDiagnostic`
 *   （code / severity / message / locator / suggestion / blocks_generation）；
 * - 映射：`app/templates/generator.py` 的 `TemplateFieldMapping`
 *   （field_path / source_id / selector）。
 *
 * 后端通过瘦事件 + ID 引用暴露诊断，前端只在本模块收敛视图模型与提交门禁，
 * 不重复定义后端枚举；宿主（对话/生成表单）接入时再把详情回填进来。
 */
import type { FileRole, TemplateInspectionDetail } from '../../lib/api/types';

export type DiagnosticSeverity = 'warning' | 'error';

/** 模板定位信息，形状对齐后端 `TemplateLocator`，缺失字段置空。 */
export interface TemplateLocatorView {
  part: string;
  paragraphIndex?: number | null;
  runStart?: number | null;
  runEnd?: number | null;
  charStart?: number | null;
  charEnd?: number | null;
  tableIndex?: number | null;
  rowIndex?: number | null;
  cellIndex?: number | null;
  sheetName?: string | null;
  rowNumber?: number | null;
  columnNumber?: number | null;
  slideIndex?: number | null;
  slideNumber?: number | null;
  shapeId?: number | null;
  shapeName?: string | null;
}

/** 一条模板诊断（诊断码、严重度、消息、位置、修改建议、是否阻断生成）。 */
export interface TemplateDiagnosticView {
  code: string;
  severity: DiagnosticSeverity;
  message: string;
  locator: TemplateLocatorView;
  suggestion: string;
  /** 阻断级问题：存在时不得展示可提交生成入口。 */
  blocksGeneration: boolean;
}

/** 一条字段映射：把模板字段绑定到某个数据源的选择器路径。 */
export interface FieldMappingView {
  fieldPath: string;
  sourceId: string;
  selector: string;
}

/** 可作为模板数据源的候选文件。 */
export interface DataSourceCandidate {
  sourceId: string;
  label: string;
  role: FileRole;
}

export interface TemplateInspectionView {
  status: TemplateInspectionDetail['status'];
  diagnostics: TemplateDiagnosticView[];
  mappings: FieldMappingView[];
  requiredFields: string[];
  dataSources: DataSourceCandidate[];
}

/** 将后端 snake_case DTO 收敛为面板使用的视图模型。 */
export function adaptTemplateInspection(
  detail: TemplateInspectionDetail,
): TemplateInspectionView {
  return {
    status: detail.status,
    diagnostics: (detail.diagnostics ?? []).map((diagnostic) => ({
      code: diagnostic.code,
      severity: diagnostic.severity,
      message: diagnostic.message,
      locator: diagnostic.locator,
      suggestion: diagnostic.suggestion,
      blocksGeneration: diagnostic.blocks_generation,
    })),
    mappings: (detail.mappings ?? []).map((mapping) => ({
      fieldPath: mapping.field_path,
      sourceId: mapping.source_id,
      selector: mapping.selector,
    })),
    requiredFields: detail.required_fields ?? [],
    dataSources: (detail.data_sources ?? []).map((source) => ({
      sourceId: source.source_id,
      label: source.label,
      role: source.role,
    })),
  };
}

/** 缺字段诊断码：模板字段没有任何数据源供给。 */
export const FIELD_MISSING_CODE = 'TEMPLATE_FIELD_MISSING';

/** 提取阻断级（阻止生成）的诊断。 */
export function blockingDiagnostics(
  diagnostics: TemplateDiagnosticView[],
): TemplateDiagnosticView[] {
  return diagnostics.filter((diagnostic) => diagnostic.blocksGeneration);
}

/** 是否存在阻断级问题。 */
export function hasBlockingDiagnostic(diagnostics: TemplateDiagnosticView[]): boolean {
  return blockingDiagnostics(diagnostics).length > 0;
}

/**
 * 从缺字段诊断中提取缺失的模板字段名。
 * 后端消息形如 `No data source supplies template field {name}.`。
 */
export function missingFieldNames(diagnostics: TemplateDiagnosticView[]): string[] {
  const names: string[] = [];
  for (const diagnostic of diagnostics) {
    if (diagnostic.code !== FIELD_MISSING_CODE) continue;
    const match = diagnostic.message.match(/field ([A-Za-z_][A-Za-z0-9_.-]*)/);
    const name = match?.[1]?.replace(/\.$/, '');
    if (name && !names.includes(name)) names.push(name);
  }
  return names;
}

export interface MappingSummary {
  mappedCount: number;
  requiredCount: number;
  /** 必填但尚未映射的模板字段。 */
  unmappedRequired: string[];
  /** 已映射字段去重集合。 */
  mappedPaths: string[];
}

/** 汇总字段映射覆盖情况：必填字段是否都已绑定数据源。 */
export function summarizeMappings(
  mappings: FieldMappingView[],
  requiredFields: string[],
): MappingSummary {
  const mappedPaths = [...new Set(mappings.map((mapping) => mapping.fieldPath))];
  const mappedSet = new Set(mappedPaths);
  const unmappedRequired = requiredFields.filter((field) => !mappedSet.has(field));
  const mappedRequiredCount = requiredFields.filter((field) => mappedSet.has(field)).length;
  return {
    mappedCount: mappedRequiredCount,
    requiredCount: requiredFields.length,
    unmappedRequired,
    mappedPaths,
  };
}

/** 返回重复映射的字段路径，保持第一次出现顺序。 */
export function duplicateMappingFieldPaths(mappings: FieldMappingView[]): string[] {
  const seen = new Set<string>();
  const duplicates: string[] = [];
  for (const mapping of mappings) {
    if (seen.has(mapping.fieldPath) && !duplicates.includes(mapping.fieldPath)) {
      duplicates.push(mapping.fieldPath);
    }
    seen.add(mapping.fieldPath);
  }
  return duplicates;
}

/** 映射引用了不存在的数据源时，返回这些悬空的 sourceId。 */
export function danglingSourceIds(
  mappings: FieldMappingView[],
  dataSources: DataSourceCandidate[],
): string[] {
  const available = new Set(dataSources.map((source) => source.sourceId));
  const dangling: string[] = [];
  for (const mapping of mappings) {
    if (!available.has(mapping.sourceId) && !dangling.includes(mapping.sourceId)) {
      dangling.push(mapping.sourceId);
    }
  }
  return dangling;
}

/** 把定位信息格式化为可读的位置描述。 */
export function describeLocator(locator: TemplateLocatorView): string {
  const parts: string[] = [];
  if (locator.sheetName) parts.push(`工作表 ${locator.sheetName}`);
  if (locator.rowNumber != null) parts.push(`第 ${locator.rowNumber} 行`);
  if (locator.columnNumber != null) parts.push(`第 ${locator.columnNumber} 列`);
  if (locator.slideNumber != null || locator.slideIndex != null) {
    const slide = locator.slideNumber ?? (locator.slideIndex ?? 0) + 1;
    parts.push(`幻灯片 ${slide}`);
  }
  if (locator.shapeName) parts.push(`形状「${locator.shapeName}」`);
  else if (locator.shapeId != null) parts.push(`形状 #${locator.shapeId}`);
  if (locator.tableIndex != null) parts.push(`表格 ${locator.tableIndex + 1}`);
  if (locator.rowIndex != null) parts.push(`行 ${locator.rowIndex + 1}`);
  if (locator.cellIndex != null) parts.push(`单元格 ${locator.cellIndex + 1}`);
  if (locator.paragraphIndex != null) parts.push(`第 ${locator.paragraphIndex + 1} 段`);
  if (locator.charStart != null) {
    const end = locator.charEnd ?? locator.charStart + 1;
    parts.push(`字符 ${locator.charStart + 1}-${end}`);
  }
  if (parts.length === 0 && locator.part) parts.push(locator.part);
  return parts.join(' · ');
}

export interface TemplateGenerationCheck {
  /** 是否可以提交生成：无阻断诊断、必填字段已映射、数据源均有效。 */
  ready: boolean;
  /** 阻断级诊断。 */
  blocking: TemplateDiagnosticView[];
  /** 必填但未映射的字段。 */
  unmappedRequired: string[];
  /** 诊断中报告缺失数据的字段。 */
  missingFields: string[];
  /** 重复设置映射的字段。 */
  duplicateMappings: string[];
  /** 映射引用的悬空数据源。 */
  danglingSources: string[];
  /** 不可提交的可读原因列表（按类别聚合）。 */
  reasons: string[];
}

/** 提交前门禁：汇总诊断、映射与数据源，判断是否允许进入模板生成。 */
export function checkTemplateGeneration(args: {
  diagnostics: TemplateDiagnosticView[];
  mappings: FieldMappingView[];
  requiredFields: string[];
  dataSources: DataSourceCandidate[];
}): TemplateGenerationCheck {
  const blocking = blockingDiagnostics(args.diagnostics);
  const summary = summarizeMappings(args.mappings, args.requiredFields);
  const missingFields = missingFieldNames(args.diagnostics);
  const duplicateMappings = duplicateMappingFieldPaths(args.mappings);
  const danglingSources = danglingSourceIds(args.mappings, args.dataSources);

  const reasons: string[] = [];
  if (blocking.length > 0) {
    reasons.push(`存在 ${blocking.length} 个阻断级模板问题，需先修复`);
  }
  if (summary.unmappedRequired.length > 0) {
    reasons.push(`必填字段尚未映射：${summary.unmappedRequired.join('、')}`);
  }
  if (duplicateMappings.length > 0) {
    reasons.push(`字段映射重复：${duplicateMappings.join('、')}`);
  }
  if (danglingSources.length > 0) {
    reasons.push(`映射引用了不可用数据源：${danglingSources.join('、')}`);
  }

  return {
    ready: reasons.length === 0,
    blocking,
    unmappedRequired: summary.unmappedRequired,
    missingFields,
    duplicateMappings,
    danglingSources,
    reasons,
  };
}
