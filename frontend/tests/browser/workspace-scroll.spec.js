const { test, expect } = require('@playwright/test');
const { default: AxeBuilder } = require('@axe-core/playwright');
async function fixture(page) {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    const body = path === '/api/auth/me' ? { id: 1, username: 'synthetic-scroll-review', full_name: 'Synthetic Review', role: 'owner', permissions: ['*'] } : path.startsWith('/api/chart-of-accounts') ? [{ id: 1, code: '1000', name: 'Synthetic Cash', account_type: 'asset', is_active: true }] : [];
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}
for (const viewport of [{ width: 1440, height: 900 }, { width: 1100, height: 640 }, { width: 810, height: 1080 }, { width: 390, height: 844 }]) {
  test(`long pages keep navigation full-height without a white gap at ${viewport.width}px`, async ({ page }) => {
    await fixture(page); await page.setViewportSize(viewport); await page.goto('/reports');
    await expect(page.locator('.shell-content')).toBeVisible();
    await page.evaluate(() => { const content = document.createElement('div'); content.style.height = '6000px'; content.textContent = 'Synthetic long-page geometry fixture'; document.querySelector('main').append(content); });
    const pane = page.locator('.shell-content'); await pane.evaluate(element => { element.scrollTop = element.scrollHeight; });
    expect(await pane.evaluate(element => element.scrollTop)).toBeGreaterThan(3000);
    expect(await page.evaluate(() => scrollY)).toBe(0);
    const topbar = await page.getByRole('banner').boundingBox(); expect(topbar.y).toBeGreaterThanOrEqual(0); expect(topbar.y + topbar.height).toBeLessThan(viewport.height);
    if (viewport.width <= 1000) await page.getByRole('button', { name: 'Open navigation', exact: true }).click();
    const sidebar = page.locator('.sidebar'), box = await sidebar.boundingBox();
    expect(box.y).toBeCloseTo(0, 0); expect(box.height).toBeCloseTo(viewport.height, 0);
    await sidebar.getByRole('button', { name: 'Administration', exact: true }).click();
    await sidebar.locator('.sidebar-scroll').evaluate(element => { element.scrollTop = element.scrollHeight; });
    const footer = await sidebar.locator('.sidebar-user').boundingBox(); expect(footer.y + footer.height).toBeLessThanOrEqual(viewport.height + 1); expect(footer.y).toBeGreaterThan(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
    if (viewport.width > 1000) {
      await sidebar.getByRole('button', { name: 'Collapse sidebar', exact: true }).click();
      const collapsed = await sidebar.boundingBox(); const main = await page.locator('.main-shell').boundingBox();
      expect(collapsed.width).toBeCloseTo(76, 0); expect(main.x).toBeCloseTo(collapsed.width, 0);
      await sidebar.getByRole('button', { name: 'Expand sidebar', exact: true }).click();
      expect((await sidebar.boundingBox()).width).toBeCloseTo(256, 0);
    } else {
      await sidebar.getByRole('button', { name: 'Close navigation', exact: true }).click();
      await expect(page.locator('.main-shell')).not.toHaveAttribute('inert', '');
    }
  });
}
test('client navigation starts at the top while browser Back restores the content position', async ({ page }) => {
  await fixture(page); await page.goto('/reports');
  const position = await page.locator('.shell-content').evaluate(element => { const target = Math.min(120, element.scrollHeight - element.clientHeight); element.scrollTop = target; return target; });
  expect(position).toBeGreaterThan(0);
  await page.locator('.sidebar').getByRole('button', { name: 'Administration', exact: true }).click();
  await page.locator('.sidebar').getByRole('link', { name: 'Users', exact: true }).click();
  await expect(page).toHaveURL(/\/users$/); expect(await page.locator('.shell-content').evaluate(element => element.scrollTop)).toBe(0);
  await page.goBack(); await expect(page).toHaveURL(/\/reports$/);
  await expect(page.getByRole('navigation', { name: 'Page location' })).toBeVisible();
  await expect.poll(() => page.locator('.shell-content').evaluate(element => element.scrollTop)).toBe(position);
});
test('the scroll frame preserves accessible page controls and print layout', async ({ page }) => {
  await fixture(page); await page.goto('/users');
  const results = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze();
  expect(results.violations.filter(v => ['serious', 'critical'].includes(v.impact))).toEqual([]);
  await page.emulateMedia({ media: 'print' });
  expect(await page.locator('.shell-content').evaluate(element => getComputedStyle(element).overflow)).toBe('visible');
});
