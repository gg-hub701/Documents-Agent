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

  const fileInput = page.getByTestId('file-upload-input');
  await fileInput.setInputFiles(
    SUPPORTED_FIXTURES.map((name) => path.join(SAMPLE_DIR, name)),
  );

  for (const fileName of SUPPORTED_FIXTURES) {
    await expect(page.getByText(fileName, { exact: true })).toBeVisible();
  }
  await expect(page.getByText('预检通过', { exact: true })).toHaveCount(
    SUPPORTED_FIXTURES.length,
  );
  await expect(page.getByText('已拒绝', { exact: true })).toHaveCount(0);

  await page.getByRole('button', { name: '新建任务' }).click();
  await expect(page.getByRole('dialog', { name: '新建任务' })).toBeVisible();
  await page
    .getByLabel('任务指令')
    .fill('核对全部上传格式，并说明每个文件的处理风险。');
  await page.getByRole('button', { name: '创建任务' }).click();

  await expect(page).toHaveURL(/\/tasks\/[0-9a-f-]{36}$/);
  const taskPathParts = page.url().split('/');
  const taskId = taskPathParts[taskPathParts.length - 1];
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

  const fileInput = page.getByTestId('file-upload-input');
  await fileInput.setInputFiles(
    path.join(BAD_CASE_DIR, 'docx-broken-v01.docx'),
  );

  await expect(
    page.getByText('docx-broken-v01.docx', { exact: true }),
  ).toBeVisible();
  await expect(page.getByText('已拒绝', { exact: true })).toBeVisible();

  await page.getByRole('button', { name: '新建任务' }).click();
  const dialog = page.getByRole('dialog', { name: '新建任务' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText('将带入')).toHaveCount(0);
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
  await page.getByTestId('file-upload-input').setInputFiles(
    path.join(SAMPLE_DIR, fixtureName),
  );
  const uploadResponse = await uploadResponsePromise;
  const upload = (await uploadResponse.json()) as {
    upload_id: string;
    status: string;
  };
  expect(upload.status).toBe('validated');

  const uploadRow = page
    .getByRole('listitem')
    .filter({ hasText: fixtureName })
    .filter({ hasText: '预检通过' });
  await expect(uploadRow).toBeVisible();

  const deleteRequestPromise = page.waitForRequest(
    (request) =>
      new URL(request.url()).pathname ===
        `/api/v1/uploads/${upload.upload_id}` &&
      request.method() === 'DELETE',
  );
  const deleteResponsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname ===
        `/api/v1/uploads/${upload.upload_id}` &&
      response.request().method() === 'DELETE',
  );
  await page.getByRole('button', { name: `移除 ${fixtureName}` }).click();

  const deleteRequest = await deleteRequestPromise;
  const deleteResponse = await deleteResponsePromise;
  expect(deleteRequest.headers()['x-doc-agent-request']).toBe('1');
  expect(deleteResponse.status()).toBe(204);
  await expect(uploadRow).toHaveCount(0);

  const missing = await page.request.get(
    `/api/v1/uploads/${upload.upload_id}`,
  );
  expect(missing.status()).toBe(404);
  expect(await missing.json()).toMatchObject({ code: 'UPLOAD_NOT_FOUND' });
});

test('T25 runs TXT and CSV read through SSE to answer and previews', async ({
  page,
}) => {
  const fixtures = ['txt-minimal-v02.txt', 'csv-minimal-v02.csv'];
  await page.goto('/tasks');

  await page.getByTestId('file-upload-input').setInputFiles(
    fixtures.map((name) => path.join(SAMPLE_DIR, name)),
  );
  await expect(page.getByText('预检通过', { exact: true })).toHaveCount(
    fixtures.length,
  );

  const sseResponse = page.waitForResponse(
    (response) =>
      response.url().includes('/events')
      && response.status() === 200
      && response.headers()['content-type']?.includes('text/event-stream') === true,
    { timeout: 30_000 },
  );

  await page.getByRole('button', { name: '新建任务' }).click();
  await page
    .getByLabel('任务指令')
    .fill('读取 TXT 和 CSV，并给出带来源定位的回答。');
  await page.getByRole('button', { name: '创建任务' }).click();

  await expect(page).toHaveURL(/\/tasks\/[0-9a-f-]{36}$/);
  await sseResponse;
  await expect(page.getByText('实时同步', { exact: true })).toBeVisible();
  await expect(
    page.locator('.task-header-status').getByLabel('状态：已完成'),
  ).toBeVisible({ timeout: 30_000 });

  await expect(page.getByText(/\[txt-minimal-v02\.txt line:1-\d+\]/)).toBeVisible();
  await expect(page.getByText(/\[csv-minimal-v02\.csv line:1-\d+\]/)).toBeVisible();
  await expect(page.getByText(/Aeque enim contingit/)).toBeVisible();
  await expect(page.getByText(/Adam Donachie/)).toBeVisible();

  await page.getByText('原稿', { exact: true }).click();
  await page
    .getByRole('listitem')
    .filter({ hasText: 'txt-minimal-v02.txt' })
    .getByRole('button', { name: /预览/ })
    .click();
  await expect(page.getByTestId('text-preview')).toContainText(
    'Aeque enim contingit',
  );

  await page
    .getByRole('listitem')
    .filter({ hasText: 'csv-minimal-v02.csv' })
    .getByRole('button', { name: /预览/ })
    .click();
  await expect(page.getByTestId('table-preview')).toContainText('Adam Donachie');
});
