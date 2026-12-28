const {test,expect}=require('@playwright/test');
test('owner links later posted Pool credit without entering original receipt or payment again',async({page})=>{
  const api='/api/reception-payment-observations';let writes=[],record={id:17,payment_date:'2026-12-28',method:'gcash',amount:'450.00',
    issuer_receipt_no:'FICT-POOL-17',online_reference:'FICT-GCASH-17',actor_display_name:'Fictional Reception',revision:2,status:'received_pending_posting',
    payment_purpose:'pool',pool_adults:3,pool_children:0,pool_service_date:'2026-12-28',pool_evidence_status:'received_pending_canonical',
    pool_later_link_available:true,reported_destination_label:'Owner GCash',verified_credit_reference:'FICT-GCASH-17',
    review_history:[{revision:2,reviewer_id:12,action:'confirm_online_credit',reason:'Original fictional admission checked'}],
    existing_payment_candidates:[{id:88,amount:'450.00',payment_date:'2026-12-28',reference:'FICT-GCASH-17',method:'gcash',status:'posted'}]};
  await page.route('**/api/**',route=>{
    const req=route.request(),p=new URL(req.url()).pathname;
    if(p==='/api/auth/me')return route.fulfill({json:{id:12,role:'owner',username:'fictional-owner',full_name:'Fictional Owner',permissions:['*']}});
    if(p==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
    if(!p.startsWith(api))return route.fulfill({status:404,json:{}});
    if(req.headers()['x-payment-operator']!=='12')return route.fulfill({status:409,json:{detail:'Account changed'}});
    if(p===api+'/owner')return route.fulfill({json:[record]});
    if(p===api+'/owner/destinations')return route.fulfill({json:[{id:501,code:'FICT-GCASH',name:'Fictional Wallet',method:'gcash'}]});
    if(p===api+'/owner/17')return route.fulfill({json:record});
    if(p===api+'/owner/17/pool-link-canonical'){writes.push(req.postDataJSON());record={...record,revision:3,status:'linked_existing',pool_later_link_available:false,pool_evidence_status:'verified_linked'};return route.fulfill({json:record});}
    return route.fulfill({status:404,json:{}});
  });
  await page.setViewportSize({width:820,height:1180});await page.goto('/reception-payments');
  await page.getByRole('button',{name:'View',exact:true}).click();const dialog=page.getByRole('dialog',{name:'Payment confirmation'});
  await expect(dialog.getByLabel('Actual credit amount')).toHaveCount(0);
  await expect(dialog.getByLabel('Original Pool receipt number')).toHaveCount(0);
  await dialog.getByLabel('Posted payment').selectOption('88');
  await dialog.getByLabel('Link review note').fill('Checked the original posted fictional credit');
  await dialog.getByRole('button',{name:'Link existing posted payment'}).click();
  await expect(page.getByText('Linked to the posted Pool payment. No payment was created.')).toBeVisible();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({expected_revision:2,existing_transaction_id:88,reason:'Checked the original posted fictional credit'});
  expect(Object.keys(writes[0]).sort()).toEqual(['existing_transaction_id','expected_revision','reason','request_key'].sort());
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});
