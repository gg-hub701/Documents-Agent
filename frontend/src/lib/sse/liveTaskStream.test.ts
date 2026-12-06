import { afterEach, describe, expect, it, vi } from 'vitest';

import { createTaskEventStream } from './liveTaskStream';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('createTaskEventStream', () => {
  it('leaves reconnection to EventSource and reports connection changes', () => {
    const close = vi.fn();
    const onOpen = vi.fn();
    const onError = vi.fn();

    class FakeEventSource {
      static instance: FakeEventSource;

      onopen: ((event: Event) => void) | null = null;
      onerror: ((event: Event) => void) | null = null;
      readonly close = close;
      readonly addEventListener = vi.fn();

      constructor(readonly url: string) {
        FakeEventSource.instance = this;
      }
    }

    vi.stubGlobal(
      'EventSource',
      FakeEventSource as unknown as typeof EventSource,
    );

    createTaskEventStream('task-1', {
      onEvent: vi.fn(),
      onOpen,
      onError,
    });

    FakeEventSource.instance.onerror?.(new Event('error'));
    expect(onError).toHaveBeenCalledOnce();
    expect(close).not.toHaveBeenCalled();

    FakeEventSource.instance.onopen?.(new Event('open'));
    expect(onOpen).toHaveBeenCalledOnce();
  });
});
