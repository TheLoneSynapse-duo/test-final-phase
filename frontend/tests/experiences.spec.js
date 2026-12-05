import { test, expect } from '@playwright/test';

test('lesson details, export/import, copied links and reviewed draft adoption work together', async ({ page, context }) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.goto('/');
  await page.getByRole('button', { name: 'Experiences', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Experience Library' })).toBeVisible();
  await expect(page.locator('.experience-card')).toHaveCount(5);

  await page.getByRole('button', { name: /Filters/ }).click();
  await page.getByText('Database Engineer', { exact: true }).first().click();
  await expect(page.locator('.experience-card')).toHaveCount(1);
  await page.getByRole('button', { name: 'Read DB Pool Oversubscription During Rollout', exact: true }).click();
  await expect(page.locator('.evidence-box')).not.toBeEmpty();
  await expect(page.locator('.lesson-item').first()).toBeVisible();
  await expect(page.locator('.source-link')).toHaveAttribute('href', /^https:\/\//);

  await page.getByRole('button', { name: 'Copy Link', exact: true }).click();
  await expect(page.getByText('Link copied', { exact: true })).toBeVisible();
  const link = await page.evaluate(() => navigator.clipboard.readText());
  await page.goto(link);
  await expect(page.getByRole('heading', { name: 'Lessons Learned', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Back', exact: true }).click();
  await page.getByRole('checkbox', { name: 'Select DB Pool Oversubscription During Rollout', exact: true }).check();

  const downloaded = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export (1)', exact: true }).click();
  const download = await downloaded;
  const stream = await download.createReadStream();
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  const exported = JSON.parse(Buffer.concat(chunks).toString());
  expect(exported.experience_count).toBe(1);
  const imported = exported.experiences[0];
  imported.title = 'Synthetic browser import lesson';
  const upload = { name: 'synthetic-lesson.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({ experiences: [imported] })) };
  await page.locator('input[type=file]').setInputFiles(upload);
  await expect(page.getByRole('dialog', { name: 'Import Preview' })).toBeVisible();
  await page.getByRole('button', { name: 'Confirm Import (1 experiences)', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Read Synthetic browser import lesson', exact: true })).toBeVisible();
  await page.locator('input[type=file]').setInputFiles(upload);
  await expect(page.getByRole('button', { name: 'Confirm Import (0 experiences)', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();

  await page.getByRole('button', { name: 'Read DB Pool Oversubscription During Rollout', exact: true }).click();
  await page.getByRole('button', { name: 'Create Draft Rule', exact: true }).click();
  await page.getByRole('button', { name: 'Review draft', exact: true }).click();
  await page.getByRole('button', { name: /Draft: DB Pool Oversubscription During Rollout/ }).click();
  await page.getByRole('button', { name: /Review & adopt in Deploy check/ }).click();
  await expect(page.getByText(/checkout-db-pool-budget v3/).first()).toBeVisible();
  await expect(page.locator('#dc-allocation')).toHaveValue('');
  await expect(page.getByRole('button', { name: 'Review & adopt', exact: true })).toBeDisabled();
  await page.locator('#dc-allocation').fill('160');
  await page.locator('#dc-allocation-source').fill('Synthetic verified connection reservation');
  await page.locator('#dc-reviewer').fill('synthetic-reviewer');
  const adopted = page.waitForResponse(response => response.url().endsWith('/api/guardrails/rules/adopt') && response.request().method() === 'POST');
  await page.getByRole('button', { name: 'Review & adopt', exact: true }).click();
  expect((await adopted).status()).toBe(200);
  expect(errors).toEqual([]);

  await page.getByRole('button', { name: 'Experiences', exact: true }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole('heading', { name: 'Experience Library' })).toBeVisible();
  const fits = await page.locator('.experiences-view').evaluate(element => element.getBoundingClientRect().right <= window.innerWidth);
  expect(fits).toBe(true);
});
