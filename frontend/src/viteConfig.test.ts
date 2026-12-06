import { describe, expect, it } from 'vitest';

import viteConfig from '../vite.config';

describe('production asset paths', () => {
  it('keeps assets at the origin root so task deep links can reload', async () => {
    const config =
      typeof viteConfig === 'function'
        ? await viteConfig({
            command: 'build',
            mode: 'production',
            isSsrBuild: false,
            isPreview: false,
          })
        : await viteConfig;
    const base = config.base ?? '/';
    const assetUrl = new URL(
      `${base.replace(/\/?$/, '/')}assets/app.js`,
      'http://localhost/tasks/01234567-89ab-cdef-0123-456789abcdef',
    );

    expect(assetUrl.pathname).toBe('/assets/app.js');
  });
});
