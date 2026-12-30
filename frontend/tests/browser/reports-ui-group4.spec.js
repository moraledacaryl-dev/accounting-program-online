const { test, expect } = require('@playwright/test');

const owner = {
  id: 1, username: 'reports-ui-audit', full_name: 'Reports Owner',
  role: 'owner', permissions: ['*'], is_active: true,
};

async function mockReports(page) {
  await page.route('**/api/**', async (route) => {
    const { pathname, searchParams } = new URL(route.request().url());
    const period = { start_date: searchParams.get('start_date'), end_date: searchParams.get('end_date') };
    let body = [];
    if (pathname === '/api/auth/me') body = owner;
    if (pathname === '/api/reports/management') body = {
      period,
      close_readiness: {
        status: 'blocked', score: 65, can_close: false,
        summary: 'Unreconciled accounts need review.', checks: [
          { key: 'unreconciled_cashflow_accounts', label: 'Unreconciled cash and bank accounts',
            value: 12, passed: false, severity: 'critical', action: 'Reconcile cash accounts' },
        ],
      },
      kpis: {
        income_total: 12345.67, expense_total: 5432.1, net_income: 6913.57,
        sales_net_total: 5000, inventory_value: 6540, ar_outstanding: 250,
        ap_outstanding: 120,
      },
      module_breakdown: [],
      exceptions: { unreconciled_cashflow_accounts: 12 },
    };
    if (pathname === '/api/reports/financial-statements') body = {
      period: { ...period, as_of_date: searchParams.get('as_of_date') || period.end_date || '2026-12-30' },
      profit_and_loss: { revenue: [{ account_code: '4000', account_name: 'Sales', family: 'revenue', balance: 12345.67 }], expenses: [], totals: { revenue: 12345.67, net_income: 6913.57 } },
      balance_sheet: { assets: [], liabilities: [], equity: [] },
      trial_balance: { debit_total: 0, credit_total: 0, rows: [] },
      cash_flow: { operating_activities: [], investing_activities: [], financing_activities: [], unclassified_activities: [], totals: { cash_in: 0, cash_out: 0, net_cash_flow: 0 } },
    };
    if (pathname === '/api/reports/ar-ap-aging') body = {
      as_of_date: searchParams.get('as_of_date') || '2026-12-30',
      receivables: { items: [], total_outstanding: 0, bucket_totals: {} },
      payables: { items: [], total_outstanding: 0, bucket_totals: {} },
    };
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

test('financial report KPIs are readable and report sections remain accessible on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockReports(page);
  await page.goto('/reports');
  await expect(page.getByRole('heading', { name: 'Reports & Reconciliation' })).toBeVisible();
  const kpi = page.locator('.report-kpi');
  await expect(kpi).toHaveCount(7);
  await expect(kpi.first()).toContainText('₱12,345.67');

  const sizes = await page.evaluate(() => ({
    contentWidth: document.documentElement.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
    kpiColumns: getComputedStyle(document.querySelector('.report-kpi-grid')).gridTemplateColumns.split(' ').length,
    labelPx: Number.parseFloat(getComputedStyle(document.querySelector('.main[data-route="/reports"] > div > .section:first-child > .form-grid label')).fontSize),
  }));
  expect(sizes.contentWidth).toBeLessThanOrEqual(sizes.viewportWidth + 1);
  expect(sizes.kpiColumns).toBe(2);
  expect(sizes.labelPx).toBeGreaterThanOrEqual(12);

  await page.getByRole('button', { name: 'Financial Statements', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Profit & Loss' })).toBeVisible();
  await expect(page.locator('table[aria-label*="financial statement"]').first()).toBeVisible();
  await page.getByRole('button', { name: 'AR, AP & Settlements', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Add Settlement Evidence' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Save Settlement Evidence' })).toBeDisabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
});

test('reports show keyboard focus and announce successful refresh', async ({ page }) => {
  await mockReports(page);
  await page.goto('/reports');
  const refresh = page.getByRole('button', { name: 'Refresh', exact: true });
  await page.bringToFront();
  await refresh.focus();
  const outline = await refresh.evaluate((node) => getComputedStyle(node).outlineStyle);
  expect(outline).not.toBe('none');
  await refresh.click();
  await expect(page.getByRole('status')).toContainText('Reports refreshed');
});

test('edited or failed periods never offer an export against the previous totals', async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await mockReports(page);
  await page.goto('/reports');
  await expect(page.locator('.report-kpi').first()).toContainText('₱12,345.67');
  const start = page.getByLabel('Period Start');
  const end = page.getByLabel('Period End');
  const oldStart = await start.inputValue();
  const exportButton = page.getByRole('button', { name: 'Export CSV', exact: true });
  const refresh = page.getByRole('button', { name: 'Refresh', exact: true });
  await start.fill('2025-04-01');
  await end.fill('2025-04-30');
  await expect(exportButton).toBeDisabled({ timeout: 2000 });
  await expect(page.getByText(/Showing report/)).toContainText(oldStart);
  await expect(page.getByText(/Refresh to apply/)).toBeVisible();
  await page.route('**/api/reports/management*', route => route.fulfill({ status: 503, json: { detail: 'Fictional outage' } }), { times: 1 });
  await refresh.click();
  await expect(page.getByRole('alert').filter({ hasText: 'Fictional outage' })).toBeVisible();
  await expect(page.getByText(/Showing report/)).toContainText(oldStart);
  await expect(exportButton).toBeDisabled();
  await refresh.click();
  await expect(page.getByText(/Showing report/)).toContainText('2025-04-01');
  await expect(exportButton).toBeEnabled();
  await page.getByLabel('Aging As Of').fill('2025-05-01');
  await expect(page.getByText('Reports refreshed.')).toHaveCount(0);
  await expect(exportButton).toBeDisabled();
  await expect(page.getByText(/Refresh to apply/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
});

test('wrong-period management figures never replace the loaded report', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockReports(page);
  await page.goto('/reports');
  const income = page.locator('.report-kpi').first();
  await expect(income).toContainText('₱12,345.67');
  await page.route('**/api/reports/management*', route => route.fulfill({ json: {
    period: { start_date: '2001-01-01', end_date: '2001-01-31' }, kpis: { income_total: 999 },
  } }));
  await page.getByRole('button', { name: 'Refresh', exact: true }).click();
  await expect(page.getByText(/Report dates could not be confirmed/)).toBeVisible();
  await expect(page.getByText(/Previous figures only/)).toBeVisible();
  await expect(income).toContainText('₱12,345.67');
  await expect(page.getByRole('button', { name: 'Export CSV', exact: true })).toBeDisabled();
});

test('a late failure cannot overwrite a newer applied period or change its CSV dates', async ({ page }) => {
  await mockReports(page);
  await page.goto('/reports');
  const exportButton = page.getByRole('button', { name: 'Export CSV', exact: true });
  await expect(exportButton).toBeEnabled();
  const refresh = page.getByRole('button', { name: 'Refresh', exact: true });
  const start = page.getByLabel('Period Start');
  await start.fill('2024-01-01');
  await page.getByLabel('Period End').fill('2024-01-31');
  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  await page.route('**/api/reports/management?*', async route => {
    await delayed;
    await route.fulfill({ status: 503, json: { detail: 'Older failure' } });
  }, { times: 1 });
  const first = page.waitForRequest(/management\?start_date=2024-01-01/);
  await refresh.click();
  await first;
  await start.fill('2024-01-02');
  await refresh.click();
  await expect(page.getByText(/Showing report/)).toContainText('2024-01-02');
  const finished = page.waitForResponse(/management\?start_date=2024-01-01/);
  release();
  await finished;
  const exported = page.waitForRequest(/management\.csv\?/);
  await exportButton.click();
  const csv = new URL((await exported).url());
  expect(csv.searchParams.get('start_date')).toBe('2024-01-02');
  expect(csv.searchParams.get('end_date')).toBe('2024-01-31');
  await expect(page.getByText('Older failure')).toHaveCount(0);
});

test('omitted date bounds use returned statement and aging dates independently', async ({ page }) => {
  await mockReports(page);
  await page.goto('/reports');
  const refresh = page.getByRole('button', { name: 'Refresh', exact: true });
  const exportButton = page.getByRole('button', { name: 'Export CSV', exact: true });
  await expect(exportButton).toBeEnabled();
  await page.getByLabel('Period Start').fill('');
  await page.getByLabel('Period End').fill('2026-10-31');
  await page.getByLabel('Aging As Of').fill('');
  await refresh.click();
  await expect(page.getByText(/Showing report/)).toContainText('dates through 2026-10-31 · Aging as of 2026-12-30');
  await page.getByRole('button', { name: 'Financial Statements', exact: true }).click();
  await expect(page.getByText('As of 2026-10-31', { exact: true })).toBeVisible();
  await page.getByLabel('Period End').fill('');
  await refresh.click();
  await expect(page.getByText(/Showing report/)).toContainText('all dates · Aging as of 2026-12-30');
  await expect(exportButton).toBeEnabled();
});

test('unconfirmed initial report retains sections without fabricated figures or a close decision', async ({ page }) => {
  await mockReports(page);
  await page.route('**/api/reports/management*', route => route.fulfill({ json: {
    kpis: { income_total: 900 }, close_readiness: { can_close: true },
  } }));
  await page.goto('/reports');
  await expect(page.getByText(/Report dates could not be confirmed/)).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Management KPIs' })).toBeVisible();
  await expect(page.locator('.report-kpi__value').first()).toHaveText('—');
  await expect(page.getByText(/Close allowed|Close blocked|Showing report/)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Export CSV', exact: true })).toBeDisabled();
});
