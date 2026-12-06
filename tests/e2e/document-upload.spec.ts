import path from 'node:path';

import { expect, test } from '@playwright/test';

const SAMPLE_DIR = path.resolve(__dirname, '../../data/fixture/samples');
const BAD_CASE_DIR = path.join(SAMPLE_DIR, 'badcases');

const SUPPORTED_FIXTURES = [
  'docx-minimal-v02.docx',
  'xlsx-minimal-v02.xlsx',
  'pptx-minimal-v02.pptx',
  'pdf-minimal-v02.pdf',
  'csv-minimal-v02.csv',
  'md-minimal-v01.md',
  'txt-minimal-v02.txt',
  'png-minimal-v02.png',
];

test('uploads every supported format and creates a persisted task', async ({
  page,
}) => {
  await page.goto('/tasks');

  const fileInput = page.locator('.composer input[type="file"]');
  await fileInput.setInputFiles(
    SUPPORTED_FIXTURES.map((name) => path.join(SAMPLE_DIR, name)),
  );

  const chips = page.locator('.composer-attach .chip');
  await expect(chips).toHaveCount(SUPPORTED_FIXTURES.length, {
    timeout: 30_000,
  });
  for (const fileName of SUPPORTED_FIXTURES) {
    await expect(chips.getByText(fileName, { exact: true })).toBeVisible();
  }
  // 预检中 状态最终会消失，失败状态不会出现
  await expect(page.locator('.composer-attach .chip.failed')).toHaveCount(0);
  await expect(chips.getByText('预检中', { exact: true })).toHaveCount(0, {
    timeout: 30_000,
  });

  await page
    .getByLabel('任务指令')
    .fill('核对全部上传格式，并说明每个文件的处理风险。');
  await page.getByRole('button', { name: '发送', exact: true }).click();

  await expect(page).toHaveURL(/(?:#\/tasks\/|\/tasks\/)[0-9a-f-]{36}$/, { timeout: 30_000 });
  const taskId = page.url().split('/').pop();
  expect(taskId).toBeTruthy();

  const response = await page.request.get(`/api/v1/tasks/${taskId}`);
  expect(response.ok()).toBeTruthy();
  const detail = await response.json();
  expect(detail.turns).toHaveLength(1);
  expect(detail.turns[0].instruction).toContain('核对全部上传格式');
  expect(
    detail.uploaded_files
      .map((file: { original_name: string }) => file.original_name)
      .sort(),
  ).toEqual([...SUPPORTED_FIXTURES].sort());
});

test('rejects a malformed DOCX before task creation', async ({ page }) => {
  await page.goto('/tasks');

  await page
    .locator('.composer input[type="file"]')
    .setInputFiles(path.join(BAD_CASE_DIR, 'docx-broken-v01.docx'));

  const failedChip = page.locator('.composer-attach .chip.failed');
  await expect(failedChip).toHaveCount(1, { timeout: 30_000 });
  await expect(failedChip.getByText('docx-broken-v01.docx')).toBeVisible();
  await expect(failedChip.getByText('失败', { exact: true })).toBeVisible();

  // 没有可用附件与指令时不能创建任务
  await expect(page.getByRole('button', { name: '发送', exact: true })).toBeDisabled();
  await expect(page).not.toHaveURL(/(?:#\/tasks\/|\/tasks\/)[0-9a-f-]{36}$/);
});

test('deletes an unconsumed upload through the protected browser flow', async ({
  page,
}) => {
  const fixtureName = 'txt-minimal-v02.txt';
  await page.goto('/tasks');

  const uploadResponsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/api/v1/uploads' &&
      response.request().method() === 'POST' &&
      response.status() === 201,
  );
  await page
    .locator('.composer input[type="file"]')
    .setInputFiles(path.join(SAMPLE_DIR, fixtureName));
  const uploadResponse = await uploadResponsePromise;
  const uploaded = await uploadResponse.json();

  const chips = page.locator('.composer-attach .chip');
  await expect(chips.getByText(fixtureName, { exact: true })).toBeVisible();

  const deleteResponsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname ===
        `/api/v1/uploads/${uploaded.upload_id}` &&
      response.request().method() === 'DELETE',
  );
  await page.getByRole('button', { name: '移除文件' }).click();
  const deleteResponse = await deleteResponsePromise;
  expect(deleteResponse.ok()).toBeTruthy();

  await expect(chips).toHaveCount(0);

  const afterDelete = await page.request.get(
    `/api/v1/uploads/${uploaded.upload_id}`,
  );
  expect(afterDelete.status()).toBe(404);
});
