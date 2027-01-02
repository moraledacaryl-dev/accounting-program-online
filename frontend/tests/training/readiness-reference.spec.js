const { test, expect } = require('@playwright/test');

async function enroll(page, role, name) {
  await page.goto('/training');
  await page.getByLabel('Your name').fill(name);
  await page.getByLabel('Your training responsibilities').selectOption('role-' + role);
  await page.getByRole('button', {name:'Start training', exact:true}).click();
  await expect(page.getByRole('heading', {name: 'Welcome back, ' + name + '.'})).toBeVisible();
}

for (const viewport of [{width:1440,height:900},{width:820,height:1180}]) {
  test('Reception readiness is reference only, no owner actions, at '+viewport.width, async ({page}) => {
    await page.setViewportSize(viewport);
    await enroll(page, 'front_desk', 'Fictional reception '+viewport.width);
    const guide=page.getByRole('region',{name:'Live work readiness'});
    await guide.getByText('Before your first real Accounting shift',{exact:true}).click();
    await expect(guide.getByText('Staying guests have complimentary pool access.',{exact:false})).toBeVisible();
    await expect(guide.getByText('Outside day visitors pay admission.',{exact:false})).toBeVisible();
    await expect(guide.getByText('At the last live review, manual cash, physical cash counts and online receipt evidence were not enabled for named staff.',{exact:false})).toBeVisible();
    await expect(guide.getByText('Saving a count does not approve or close it.',{exact:false})).toBeVisible();
    await expect(guide.getByText('different authorized named user in Approvals.',{exact:false})).toBeVisible();
    await expect(guide.getByText('Named staff readiness:',{exact:false})).toHaveCount(0);
    await expect(guide.getByText('complete-day Pool receipt review',{exact:false})).toHaveCount(0);
    await expect(guide.locator('a, button, input, select, textarea, form')).toHaveCount(0);
    const progress=page.locator('.training-progress strong');
    const before=await progress.textContent();
    await guide.getByText('Quick check:',{exact:false}).click();
    await expect(guide.getByText('No. Keep the amount and supporting evidence safe, then ask your supervisor to verify the box and your access.',{exact:true})).toBeVisible();
    await expect(progress).toHaveText(before);
    await expect(page.getByRole('button',{name:'Continue training →'})).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1)).toBeTruthy();
  });
}

test('Owner readiness explains review-only actions without creating transactions', async ({page}) => {
  await enroll(page, 'owner', 'Fictional owner');
  const guide=page.getByRole('region',{name:'Live work readiness'});
  await guide.getByText('Owner: verify readiness before staff start real work',{exact:true}).click();
  await expect(guide.getByText('Save scope review records intent only; it does not grant access or enable a feature.',{exact:false})).toBeVisible();
  await expect(guide.getByText('Stage evidence only.',{exact:false})).toBeVisible();
  await expect(guide.getByText('A blank is not a counted zero.',{exact:false})).toBeVisible();
  await expect(guide.getByText('linked correction the next day, hold the day’s proof for review',{exact:false})).toBeVisible();
  await expect(guide.getByText('Other (non-Pool) receipt remains excluded only while its original checked report is still valid',{exact:false})).toBeVisible();
  await expect(guide.getByText('replacing the count invalidates its previous review.',{exact:false})).toBeVisible();
  await expect(guide.locator('a, button, input, select, textarea, form')).toHaveCount(0);
  await guide.getByText('Quick check:',{exact:false}).click();
  await expect(guide.getByText('Neither review grants staff access or posts a financial record.',{exact:false})).toBeVisible();
});
