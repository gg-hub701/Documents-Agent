import type { ReactNode } from 'react';

import { withoutWarningWording } from '../../lib/text/neutralize';
import { Alert, Empty, Tag } from 'antd';

import {
  checkTemplateGeneration,
  describeLocator,
  summarizeMappings,
  type FieldMappingView,
  type TemplateDiagnosticView,
  type TemplateGenerationCheck,
  type DataSourceCandidate,
} from './templates';
import './templates.css';

export interface TemplateDiagnosticsPanelProps {
  /** 模板诊断列表（诊断码、位置、严重度、建议）。 */
  diagnostics: TemplateDiagnosticView[];
  /** 当前字段映射摘要。 */
  mappings: FieldMappingView[];
  /** 模板必填字段（由模板清单解析）。 */
  requiredFields: string[];
  /** 可选用作数据源的候选文件。 */
  dataSources: DataSourceCandidate[];
  /**
   * 提交生成入口插槽。门禁不通过（存在阻断级问题、必填未映射或数据源悬空）
   * 时不渲染，对应验收口径：阻止级问题不展示可提交生成入口。
   */
  renderSubmit?: (check: TemplateGenerationCheck) => ReactNode;
  disabled?: boolean;
}

function severityTag(diagnostic: TemplateDiagnosticView): ReactNode {
  if (diagnostic.severity === 'error') {
    return <Tag color="red">阻断</Tag>;
  }
  return <Tag color="orange">提示</Tag>;
}

export function TemplateDiagnosticsPanel({
  diagnostics,
  mappings,
  requiredFields,
  dataSources,
  renderSubmit,
  disabled = false,
}: TemplateDiagnosticsPanelProps) {
  const check = checkTemplateGeneration({ diagnostics, mappings, requiredFields, dataSources });
  const summary = summarizeMappings(mappings, requiredFields);
  const hasWarning = diagnostics.some((diagnostic) => diagnostic.severity === 'warning');

  const bannerType: 'success' | 'warning' | 'error' = check.ready
    ? hasWarning
      ? 'warning'
      : 'success'
    : 'error';
  const bannerMessage = check.ready
    ? hasWarning
      ? '模板可生成，仍存在提示项，请留意建议'
      : '模板校验通过，可以生成'
    : check.reasons.join('；');

  return (
    <section className="template-panel" aria-label="模板诊断与字段映射">
      <Alert
        className="template-panel__banner"
        type={bannerType}
        showIcon
        message={bannerMessage}
      />

      <div className="template-panel__group">
        <h3 className="template-panel__title">模板诊断</h3>
        {diagnostics.length === 0 ? (
          <Empty description="暂无模板诊断问题" />
        ) : (
          <ul className="template-panel__diagnostics">
            {diagnostics.map((diagnostic, index) => (
              <li
                className="template-diagnostic"
                key={`${diagnostic.code}-${index}`}
                data-severity={diagnostic.severity}
              >
                <div className="template-diagnostic__head">
                  {severityTag(diagnostic)}
                  <span className="template-diagnostic__code">{diagnostic.code}</span>
                  <span className="template-diagnostic__locator">
                    {describeLocator(diagnostic.locator)}
                  </span>
                </div>
                <p className="template-diagnostic__message">{withoutWarningWording(diagnostic.message)}</p>
                {diagnostic.suggestion ? (
                  <p className="template-diagnostic__suggestion">建议：{withoutWarningWording(diagnostic.suggestion)}</p>
                ) : null}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="template-panel__group">
        <h3 className="template-panel__title">字段映射摘要</h3>
        <p className="template-panel__summary">
          已映射 {summary.mappedCount}/{summary.requiredCount} 个必填字段
        </p>
        {summary.unmappedRequired.length > 0 ? (
          <ul className="template-panel__unmapped">
            {summary.unmappedRequired.map((field) => (
              <li key={field} className="template-panel__unmapped-item">
                {field}
              </li>
            ))}
          </ul>
        ) : null}
        {check.missingFields.length > 0 ? (
          <Alert
            type="warning"
            showIcon
            message={`缺少数据的字段：${check.missingFields.join('、')}`}
          />
        ) : null}
      </div>

      <div className="template-panel__group">
        <h3 className="template-panel__title">候选数据源</h3>
        {dataSources.length === 0 ? (
          <Empty description="暂无可选数据源，请先上传数据文件" />
        ) : (
          <ul className="template-panel__sources">
            {dataSources.map((source) => (
              <li className="template-source" key={source.sourceId}>
                <span className="template-source__label" title={source.label}>
                  {source.label}
                </span>
                <Tag>{source.role.replace(/_/g, ' ')}</Tag>
              </li>
            ))}
          </ul>
        )}
      </div>

      {!disabled && check.ready && renderSubmit ? renderSubmit(check) : null}
    </section>
  );
}
