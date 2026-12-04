import { expect, test } from '@playwright/test';

test('waits for health before rendering and retries after failure', async ({
  page,
}) => {
  let healthRequestCount = 0;
  let signalFirstHealthStarted = (): void => {};
  const firstHealthStarted = new Promise<void>((resolve) => {
    signalFirstHealthStarted = resolve;
  });
  let releaseFirstHealth = (): void => {};
  const firstHealthMayFinish = new Promise<void>((resolve) => {
    releaseFirstHealth = resolve;
  });

  await page.route('**/health', async (route) => {
    healthRequestCount += 1;
    if (healthRequestCount === 1) {
      signalFirstHealthStarted();
      await firstHealthMayFinish;
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'error' }),
      });
      return;
    }
    await route.continue();
  });

  const navigation = page.goto('/tasks');
  await firstHealthStarted;
  await page.evaluate(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
  );

  await expect(
    page.getByRole('button', { name: '新建任务', exact: true }),
  ).toHaveCount(0);
  await expect(page.getByRole('alert')).toHaveCount(0);

  releaseFirstHealth();
  await navigation;
  await expect(page.getByRole('alert')).toContainText(
    '本地服务连接失败',
  );

  const secondHealthRequest = page.waitForRequest(
    (request) => new URL(request.url()).pathname === '/health',
  );
  await page.getByRole('button', { name: '重试', exact: true }).click();
  await secondHealthRequest;

  await expect(
    page.getByRole('button', { name: '新建任务', exact: true }),
  ).toBeVisible();
  expect(healthRequestCount).toBe(2);
});
