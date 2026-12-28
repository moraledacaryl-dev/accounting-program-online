const {test,expect}=require('@playwright/test');
test('owner complete Pool register requires exact selection, independent totals and original artifact',async({page})=>{
  let complete=false,writes=[];const base='/api/pool-complete-day';
  await page.route('**/api/**',route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==='/api/auth/me')return route.fulfill({json:{id:1,username:'fictional-owner',role:'owner',permissions:['*']}});
    if(p==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!p.startsWith(base))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-pool-register-operator']!=='1')return route.fulfill({status:409,json:{detail:'Account changed'}});
    if(p.endsWith('/owner/certify')){writes.push(req.postDataJSON());complete=true;return route.fulfill({json:{id:5,status:'Register certificate recorded'}});}
    return route.fulfill({json:{complete,certificate_id:complete?5:null,hold_reason:complete?null:'Independent original complete receipt register is required.',
      candidate:{members:[{transaction_id:11,receipt_no:'FICT-CASH',method:'cash',adults:3,children:0,centavos:45000},
        {transaction_id:12,receipt_no:'FICT-GCASH',method:'gcash',adults:1,children:1,centavos:25025}]}}});
  });
  await page.setViewportSize({width:1024,height:768});await page.goto('/pool-day-close?pool_day=2026-01-03');
  await expect(page.getByLabel('Business date')).toHaveValue('2026-01-03');
  const links = page.getByRole('navigation',{name:'Resolve Pool receipts'});
  await expect(links.getByText('Pool cash proof')).toHaveAttribute('href','/pool-cash-proof?pool_day=2026-01-03');
  await expect(links.getByText('Review online receipts')).toHaveAttribute('href','/reception-payments?pool_day=2026-01-03');
  await expect(links.getByText('Review cash entries')).toHaveAttribute('href','/daily-cash-entry');
  await expect(page.getByRole('heading',{name:'Complete Pool register'})).toBeVisible();
  await expect(page.getByLabel('Cash Receipts',{exact:true})).toHaveValue('');
  await expect(page.getByRole('button',{name:'Record complete register proof'})).toBeDisabled();
  await page.getByLabel('Match receipt FICT-CASH').check();await page.getByLabel('Match receipt FICT-GCASH').check();
  const rows=[['Cash','1','3','0','450'],['GCash','1','1','1','250.25'],['Bank transfer','0','0','0','0']];
  for(const [label,n,a,ch,amount] of rows){
    await page.getByLabel(label+' Receipts',{exact:true}).fill(n);await page.getByLabel(label+' Paid adults',{exact:true}).fill(a);
    await page.getByLabel(label+' Paid children',{exact:true}).fill(ch);await page.getByLabel(label+' Amount (PHP)',{exact:true}).fill(amount);
  }
  await page.getByLabel('Original complete register PDF or photo').setInputFiles({name:'fictional.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4 fictional')});
  await page.getByLabel('What complete register was checked?').fill('Complete original fictional register independently reviewed');
  await page.getByText('The original register shows no unresolved discounts, adjustments, refunds or mixed payments.').click();
  await page.getByRole('button',{name:'Record complete register proof'}).click();
  await expect(page.getByText('Complete recorded receipt source verified')).toBeVisible();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({selected_transaction_ids:[11,12],totals:{cash:{receipt_count:1,adults:3,children:0,centavos:45000},
    gcash:{receipt_count:1,adults:1,children:1,centavos:25025},bank_transfer:{receipt_count:0,adults:0,children:0,centavos:0}},register_mime:'application/pdf',no_adjustments:true});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});
