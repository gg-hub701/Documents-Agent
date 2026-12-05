import { expect, test } from '@playwright/test';

test('surfaces the backend connection state and recovers on reload', async ({
  page,
}) => {
  await page.route('**/api/v1/tasks*', (route) =>
    route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'backend offline' }),
    }),
  );

  await page.goto('/tasks');
  await expect(page.getByText('后端离线', { exact: true })).toBeVisible({
    timeout: 30_000,
  });
  // 后端不可用时仍然渲染输入区，用户可以先把意图写下来
  await expect(page.getByLabel('任务指令')).toBeVisible();

  await page.unroute('**/api/v1/tasks*');
  await page.reload();
  await expect(page.getByText('后端已连接', { exact: true })).toBeVisible({
    timeout: 30_000,
  });
});
