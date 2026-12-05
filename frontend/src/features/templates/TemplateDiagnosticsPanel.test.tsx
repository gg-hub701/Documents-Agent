// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { FieldMappingView, TemplateDiagnosticView } from './templates';
import { TemplateDiagnosticsPanel } from './TemplateDiagnosticsPanel';

const diagnostics: TemplateDiagnosticView[] = [
  {
    code: 'TEMPLATE_MARKER_UNCLOSED',
    severity: 'error',
    message: '模板控制块未闭合',
    locator: { part: 'body', paragraphIndex: 2, charStart: 12, charEnd: 20 },
    suggestion: '补齐对应的闭合标记',
    blocksGeneration: true,
  },
  {
    code: 'TEMPLATE_MARKER_DUPLICATE',
    severity: 'warning',
    message: '字段标记重复出现',
    locator: { part: 'body' },
    suggestion: '确认是否需要重复占位',
    blocksGeneration: false,
  },
];

const mappings: FieldMappingView[] = [
  { fieldPath: 'name', sourceId: 'src-1', selector: 'name' },
];

const dataSources = [
  { sourceId: 'src-1', label: '客户名单.xlsx', role: 'data_source' as const },
];

afterEach(cleanup);

describe('TemplateDiagnosticsPanel', () => {
  it('renders diagnostic code, severity, location and suggestion', () => {
    render(
      <TemplateDiagnosticsPanel
        diagnostics={diagnostics}
        mappings={mappings}
        requiredFields={['name']}
        dataSources={dataSources}
      />,
    );
    expect(screen.getByText('TEMPLATE_MARKER_UNCLOSED')).toBeTruthy();
    expect(screen.getByText('模板控制块未闭合')).toBeTruthy();
    expect(screen.getByText(/第 3 段/)).toBeTruthy();
    expect(screen.getByText(/补齐对应的闭合标记/)).toBeTruthy();
    expect(screen.getAllByText('阻断')).toHaveLength(1);
    expect(screen.getAllByText('提示')).toHaveLength(1);
  });

  it('shows mapping summary and candidate data sources', () => {
    render(
      <TemplateDiagnosticsPanel
        diagnostics={[]}
        mappings={mappings}
        requiredFields={['name', 'address']}
        dataSources={dataSources}
      />,
    );
    expect(screen.getByText(/已映射 1\/2 个必填字段/)).toBeTruthy();
    expect(screen.getByText('address')).toBeTruthy();
    expect(screen.getByText('客户名单.xlsx')).toBeTruthy();
  });

  it('does not render the submit entry when a blocking issue exists', () => {
    const renderSubmit = vi.fn();
    render(
      <TemplateDiagnosticsPanel
        diagnostics={diagnostics}
        mappings={mappings}
        requiredFields={['name']}
        dataSources={dataSources}
        renderSubmit={renderSubmit}
      />,
    );
    expect(renderSubmit).not.toHaveBeenCalled();
  });

  it('renders the submit entry only when the gate passes', () => {
    const renderSubmit = vi.fn(() => <button type="button">生成文档</button>);
    render(
      <TemplateDiagnosticsPanel
        diagnostics={[]}
        mappings={mappings}
        requiredFields={['name']}
        dataSources={dataSources}
        renderSubmit={renderSubmit}
      />,
    );
    expect(renderSubmit).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: '生成文档' })).toBeTruthy();
  });

  it('does not render the submit entry for duplicate field mappings', () => {
    const renderSubmit = vi.fn(() => <button type="button">生成文档</button>);
    render(
      <TemplateDiagnosticsPanel
        diagnostics={[]}
        mappings={[
          { fieldPath: 'name', sourceId: 'src-1', selector: 'name' },
          { fieldPath: 'name', sourceId: 'src-1', selector: 'alias' },
        ]}
        requiredFields={['name']}
        dataSources={dataSources}
        renderSubmit={renderSubmit}
      />,
    );
    expect(renderSubmit).not.toHaveBeenCalled();
  });

  it('lists missing fields as a data-gap hint', () => {
    render(
      <TemplateDiagnosticsPanel
        diagnostics={[
          {
            code: 'TEMPLATE_FIELD_MISSING',
            severity: 'error',
            message: 'No data source supplies template field address.',
            locator: { part: 'body' },
            suggestion: '为该字段选择数据源',
            blocksGeneration: false,
          },
        ]}
        mappings={mappings}
        requiredFields={['name', 'address']}
        dataSources={dataSources}
      />,
    );
    expect(screen.getByText(/缺少数据的字段：address/)).toBeTruthy();
  });
});
