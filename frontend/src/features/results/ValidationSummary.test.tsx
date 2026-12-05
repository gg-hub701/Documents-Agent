// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { buildTaskResultModel } from './resultModel';
import { makeGenerateThenConvertDetail } from './taskDetailFixture';
import { ValidationSummary } from './ValidationSummary';

afterEach(() => {
  cleanup();
});

function validationModel(severity: string) {
  const detail = makeGenerateThenConvertDetail();
  return buildTaskResultModel({
    ...detail,
    recent_events: [
      {
        event_id: 91,
        type: 'validation.finished',
        message: '验证器返回结论',
        severity,
        created_at: '2026-11-28T09:00:00Z',
      },
    ],
  });
}

describe('validation severity normalization', () => {
  it.each([
    ['success', '通过'],
    ['passed', '通过'],
    ['warning', '通过'],
    ['error', '未通过'],
    ['failed', '未通过'],
  ])('maps %s to %s', (severity, label) => {
    render(<ValidationSummary model={validationModel(severity)} />);

    const entries = screen.getByLabelText('验证器结论');
    expect(entries.textContent).toContain(label);
  });

  it('renders unknown severities as neutral instead of warning', () => {
    render(<ValidationSummary model={validationModel('unexpected')} />);

    const entries = screen.getByLabelText('验证器结论');
    expect(entries.textContent).toContain('未识别');
    expect(entries.querySelector('.tone-warning')).toBeNull();
    expect(entries.querySelector('.tone-neutral')).toBeTruthy();
  });
});
