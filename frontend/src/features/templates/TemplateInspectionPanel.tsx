import { useQuery } from '@tanstack/react-query';
import { Alert, Skeleton } from 'antd';
import type { ReactNode } from 'react';

import { getTemplateInspection } from '../../lib/api/client';
import type { TemplateInspectionDetail } from '../../lib/api/types';
import { TASK_EVENT_QUERY_KEYS } from '../../lib/sse/taskEvents';
import {
  adaptTemplateInspection,
  type TemplateGenerationCheck,
} from './templates';
import { TemplateDiagnosticsPanel } from './TemplateDiagnosticsPanel';

export interface TemplateInspectionPanelProps {
  taskId: string;
  inspectionId: string;
  loadInspection?: (
    taskId: string,
    inspectionId: string,
  ) => Promise<TemplateInspectionDetail>;
  renderSubmit?: (check: TemplateGenerationCheck) => ReactNode;
}

export function TemplateInspectionPanel({
  taskId,
  inspectionId,
  loadInspection = getTemplateInspection,
  renderSubmit,
}: TemplateInspectionPanelProps) {
  const inspectionQuery = useQuery({
    queryKey: TASK_EVENT_QUERY_KEYS.templateInspection(taskId, inspectionId),
    queryFn: () => loadInspection(taskId, inspectionId),
    enabled: Boolean(taskId && inspectionId),
    retry: false,
  });

  if (inspectionQuery.isPending) {
    return <Skeleton active paragraph={{ rows: 4 }} />;
  }
  if (inspectionQuery.isError || !inspectionQuery.data) {
    return (
      <Alert
        type="error"
        showIcon
        message="模板诊断载入失败"
        description="请稍后重试，当前不能提交模板生成。"
      />
    );
  }

  const inspection = adaptTemplateInspection(inspectionQuery.data);
  return (
    <TemplateDiagnosticsPanel
      diagnostics={inspection.diagnostics}
      mappings={inspection.mappings}
      requiredFields={inspection.requiredFields}
      dataSources={inspection.dataSources}
      renderSubmit={renderSubmit}
    />
  );
}
