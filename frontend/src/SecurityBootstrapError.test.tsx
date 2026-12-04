// @vitest-environment jsdom

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { SecurityBootstrapError } from './SecurityBootstrapError';

describe('SecurityBootstrapError', () => {
  it('shows a visible failure and retries', () => {
    const onRetry = vi.fn();
    render(<SecurityBootstrapError onRetry={onRetry} />);

    expect(screen.getByRole('alert').textContent).toContain(
      '本地服务连接失败',
    );
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalledOnce();
  });
});
