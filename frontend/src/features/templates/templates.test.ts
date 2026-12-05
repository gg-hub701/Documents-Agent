import { describe, expect, it } from 'vitest';

import {
  blockingDiagnostics,
  checkTemplateGeneration,
  danglingSourceIds,
  describeLocator,
  hasBlockingDiagnostic,
  missingFieldNames,
  summarizeMappings,
  type DataSourceCandidate,
  type FieldMappingView,
  type TemplateDiagnosticView,
  type TemplateLocatorView,
} from './templates';

function locator(overrides: Partial<TemplateLocatorView> = {}): TemplateLocatorView {
  return { part: 'body', ...overrides };
}

function diagnostic(
  code: string,
  overrides: Partial<TemplateDiagnosticView> = {},
): TemplateDiagnosticView {
  return {
    code,
    severity: 'error',
    message: '',
    locator: locator(),
    suggestion: '',
    blocksGeneration: true,
    ...overrides,
  };
}

const sources: DataSourceCandidate[] = [
  { sourceId: 'src-1', label: '客户名单.xlsx', role: 'data_source' },
  { sourceId: 'src-2', label: '参考说明.docx', role: 'reference_image' },
];

describe('blockingDiagnostics / hasBlockingDiagnostic', () => {
  it('keeps only blocking diagnostics', () => {
    const items = [
      diagnostic('TEMPLATE_FIELD_MISSING', { blocksGeneration: true }),
      diagnostic('TEMPLATE_MARKER_DUPLICATE', {
        severity: 'warning',
        blocksGeneration: false,
      }),
    ];
    expect(blockingDiagnostics(items)).toHaveLength(1);
    expect(hasBlockingDiagnostic(items)).toBe(true);
    expect(hasBlockingDiagnostic([items[1]])).toBe(false);
  });
});

describe('missingFieldNames', () => {
  it('extracts field names from missing-field diagnostics', () => {
    const items = [
      diagnostic('TEMPLATE_FIELD_MISSING', {
        message: 'No data source supplies template field address.',
      }),
      diagnostic('TEMPLATE_FIELD_MISSING', {
        message: 'No data source supplies template field amount.',
      }),
      diagnostic('TEMPLATE_MARKER_UNCLOSED', { message: 'unclosed marker' }),
    ];
    expect(missingFieldNames(items)).toEqual(['address', 'amount']);
  });

  it('preserves dots and hyphens in backend field names', () => {
    const items = [
      diagnostic('TEMPLATE_FIELD_MISSING', {
        message: 'No data source supplies template field customer.display-name.',
      }),
    ];
    expect(missingFieldNames(items)).toEqual(['customer.display-name']);
  });
});

describe('summarizeMappings', () => {
  const mappings: FieldMappingView[] = [
    { fieldPath: 'name', sourceId: 'src-1', selector: 'name' },
    { fieldPath: 'name', sourceId: 'src-1', selector: 'name' },
    { fieldPath: 'amount', sourceId: 'src-1', selector: 'total' },
    { fieldPath: 'notes', sourceId: 'src-1', selector: 'notes' },
  ];

  it('counts mapped paths and lists unmapped required fields', () => {
    const summary = summarizeMappings(mappings, ['name', 'amount', 'address']);
    expect(summary.mappedCount).toBe(2);
    expect(summary.requiredCount).toBe(3);
    expect(summary.unmappedRequired).toEqual(['address']);
  });
});

describe('danglingSourceIds', () => {
  it('flags mappings referencing unavailable sources', () => {
    const mappings: FieldMappingView[] = [
      { fieldPath: 'name', sourceId: 'src-1', selector: 'name' },
      { fieldPath: 'address', sourceId: 'src-999', selector: 'addr' },
    ];
    expect(danglingSourceIds(mappings, sources)).toEqual(['src-999']);
  });
});

describe('describeLocator', () => {
  it('builds a readable position for worksheet cells', () => {
    expect(
      describeLocator(locator({ sheetName: '收入表', rowNumber: 5, columnNumber: 3 })),
    ).toBe('工作表 收入表 · 第 5 行 · 第 3 列');
  });

  it('builds a readable position for slides and shapes', () => {
    expect(
      describeLocator(locator({ slideNumber: 2, shapeName: '标题占位符' })),
    ).toBe('幻灯片 2 · 形状「标题占位符」');
  });

  it('falls back to the part when no detail is present', () => {
    expect(describeLocator(locator({ part: 'header' }))).toBe('header');
  });
});

describe('checkTemplateGeneration', () => {
  const base = {
    diagnostics: [] as TemplateDiagnosticView[],
    mappings: [] as FieldMappingView[],
    requiredFields: [] as string[],
    dataSources: sources,
  };

  it('is ready when no blocking issue, required fields mapped, sources valid', () => {
    const check = checkTemplateGeneration({
      ...base,
      mappings: [{ fieldPath: 'name', sourceId: 'src-1', selector: 'name' }],
      requiredFields: ['name'],
    });
    expect(check.ready).toBe(true);
    expect(check.reasons).toEqual([]);
  });

  it('blocks on a blocking diagnostic', () => {
    const check = checkTemplateGeneration({
      ...base,
      diagnostics: [diagnostic('TEMPLATE_MARKER_UNCLOSED', { blocksGeneration: true })],
    });
    expect(check.ready).toBe(false);
    expect(check.blocking).toHaveLength(1);
    expect(check.reasons[0]).toContain('阻断级');
  });

  it('reports unmapped required fields', () => {
    const check = checkTemplateGeneration({
      ...base,
      requiredFields: ['name', 'address'],
      mappings: [{ fieldPath: 'name', sourceId: 'src-1', selector: 'name' }],
    });
    expect(check.ready).toBe(false);
    expect(check.unmappedRequired).toEqual(['address']);
  });

  it('reports dangling data sources', () => {
    const check = checkTemplateGeneration({
      ...base,
      mappings: [{ fieldPath: 'name', sourceId: 'src-999', selector: 'name' }],
      requiredFields: ['name'],
    });
    expect(check.ready).toBe(false);
    expect(check.danglingSources).toEqual(['src-999']);
  });

  it('blocks duplicate field mappings before submission', () => {
    const check = checkTemplateGeneration({
      ...base,
      mappings: [
        { fieldPath: 'name', sourceId: 'src-1', selector: 'name' },
        { fieldPath: 'name', sourceId: 'src-1', selector: 'alias' },
      ],
      requiredFields: ['name'],
    });
    expect(check.ready).toBe(false);
    expect(check.duplicateMappings).toEqual(['name']);
    expect(check.reasons).toContain('字段映射重复：name');
  });
});
