// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { TemplateInspectionDetail } from '../../lib/api/types';
import { TemplateInspectionPanel } from './TemplateInspectionPanel';

const detail: TemplateInspectionDetail = {
  inspection_id: 'inspection-1',
  task_id: 'task-1',
  status: 'blocked',
  diagnostics: [
    {
      code: 'TEMPLATE_MARKER_UNCLOSED',
      severity: 'error',
      message: '模板控制块未闭合',
      locator: { part: 'body', paragraph_index: 2 },
      suggestion: '补齐闭合标记',
      blocks_generation: true,
    },
  ],
  required_fields: ['name', 'address'],
  mappings: [
    { field_path: 'name', source_id: 'src-1', selector: 'name' },
  ],
  data_sources: [
    { source_id: 'src-1', label: '客户名单.xlsx', role: 'data_source' },
  ],
};

afterEach(cleanup);

function renderPanel(loadInspection = vi.fn().mockResolvedValue(detail)) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <TemplateInspectionPanel
        taskId="task-1"
        inspectionId="inspection-1"
        loadInspection={loadInspection}
      />
    </QueryClientProvider>,
  );
  return loadInspection;
}

describe('TemplateInspectionPanel', () => {
  it('loads and renders the task inspection through the production panel', async () => {
    const loadInspection = renderPanel();

    expect(await screen.findByText('TEMPLATE_MARKER_UNCLOSED')).toBeTruthy();
    expect(screen.getByText('已映射 1/2 个必填字段')).toBeTruthy();
    expect(screen.getByText('客户名单.xlsx')).toBeTruthy();
    expect(loadInspection).toHaveBeenCalledWith('task-1', 'inspection-1');
  });

  it('does not expose a submit action for a blocked inspection', async () => {
    const renderSubmit = vi.fn(() => <button type="button">生成文档</button>);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <TemplateInspectionPanel
          taskId="task-1"
          inspectionId="inspection-1"
          loadInspection={vi.fn().mockResolvedValue(detail)}
          renderSubmit={renderSubmit}
        />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('模板控制块未闭合')).toBeTruthy();
    expect(renderSubmit).not.toHaveBeenCalled();
  });

  it('shows a load error instead of a false success state', async () => {
    renderPanel(vi.fn().mockRejectedValue(new Error('network unavailable')));

    expect(await screen.findByText('模板诊断载入失败')).toBeTruthy();
  });
});
