const {test,expect}=require('@playwright/test');

async function fixture(page, permissions=['*']) {
  const sourceRow={id:11,source_type:'pos_room_charge',source_id:45,external_id:'SYNTHETIC-POS-REFERENCE',counterparty_name:'Synthetic Guest / Business With a Very Long Display Name for Mobile Layout',receivable_type:'guest_balance',transaction_date:'2026-12-27',due_date:'2026-12-31',gross_amount:1234.56,amount_collected:100,balance_due:1134.56,status:'partial',notes:'Fictional source evidence',bir_include:true};
  const settledRow={...sourceRow,id:12,source_type:null,source_id:null,external_id:null,counterparty_name:'Synthetic Settled Account',gross_amount:100,amount_collected:100,balance_due:0,status:'settled'};
  const rows=[sourceRow,settledRow];
  const mutations=[];
  await page.route('**/api/**',async route=>{
    const req=route.request(), pathname=new URL(req.url()).pathname.replace(/\/$/,'');
    let body=[];
    if(pathname==='/api/auth/me')body={id:1,username:'synthetic-accountant',role:'accounting_admin',permissions,full_name:'Synthetic Accountant'};
    if(pathname==='/api/auth/csrf')body={csrf_token:'synthetic-test-token'};
    if(pathname==='/api/financial-accounts')body=[{id:1,code:'DEMO-DRAWER',name:'Fictional Drawer',account_type:'cash_drawer'}];
    if(pathname==='/api/receivables' && req.method()==='GET')body=rows;
    if(pathname==='/api/receivables' && req.method()==='POST'){
      const payload=req.postDataJSON();
      mutations.push({method:'POST',pathname,payload});
      body={id:99,...payload,balance_due:payload.gross_amount};
      rows.push(body);
    }else if(pathname==='/api/receivables/11' && req.method()==='PUT'){
      const payload=req.postDataJSON();
      mutations.push({method:'PUT',pathname,payload});
      body={...rows[0],...payload}; rows[0]=body;
    }else if(pathname.startsWith('/api/receivables/') && req.method()!=='GET') {
      mutations.push({method:req.method(),pathname,payload:req.postDataJSON()});
    }
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
  return {sourceRow,mutations};
}

for (const viewport of [{width:1920,height:1080},{width:1536,height:864},{width:820,height:1180},{width:390,height:844}]) {
  test(`receivable register appears first and drawer retains all fields at ${viewport.width}px`,async({page})=>{
    const data=await fixture(page);
    await page.setViewportSize(viewport);
    await page.goto('/cashflow/receivables');
    await expect(page.getByText(data.sourceRow.counterparty_name,{exact:true})).toBeVisible();
    await expect(page.getByText('POS room charge #45 · SYNTHETIC-POS-REFERENCE',{exact:true})).toBeVisible();
    await expect(page.getByLabel('Customer / Source',{exact:true})).toHaveCount(0);
    await expect(page.getByRole('heading',{name:'Open Payments to Receive'})).toBeVisible();
    await page.getByRole('button',{name:'Add Balance',exact:true}).click();
    const drawer=page.getByRole('dialog',{name:'Add Balance to Collect'});
    await expect(drawer).toBeVisible();
    await expect(drawer.getByLabel('Customer / Source',{exact:true})).toHaveAttribute('required','');
    await expect(drawer.getByLabel('Total Amount',{exact:true})).toHaveAttribute('min','0.01');
    await expect(drawer.getByLabel('Type',{exact:true})).toHaveValue('guest_balance');
    await expect(drawer.getByLabel('Include in BIR',{exact:true})).toHaveValue('false');
    await expect(drawer.getByLabel('Date',{exact:true})).toBeVisible();
    await expect(drawer.getByLabel('Due Date',{exact:true})).toBeVisible();
    await expect(drawer.getByLabel('Notes',{exact:true})).toBeVisible();
    await drawer.getByRole('button',{name:'Save Balance',exact:true}).click();
    expect(data.mutations).toHaveLength(0);
    await drawer.getByRole('button',{name:'Close panel',exact:true}).click();
    await expect(drawer).toHaveCount(0);
    await page.getByRole('row').filter({hasText:data.sourceRow.counterparty_name}).getByRole('button',{name:'Edit',exact:true}).click();
    const edit=page.getByRole('dialog',{name:'Edit Balance'});
    await expect(edit.getByLabel('Collected to Date',{exact:true})).toHaveAttribute('readonly','');
    await expect(edit.getByLabel('Status',{exact:true})).toHaveValue('partial');
    await expect(edit.getByLabel('Total Amount',{exact:true})).toHaveValue('1234.56');
    await edit.getByRole('button',{name:'Close panel',exact:true}).click();
    await expect(edit).toHaveCount(0);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    expect(data.mutations).toHaveLength(0);
  });
}

test('save and edit preserve current source, collection status and existing payload semantics', async ({page})=>{
  const data=await fixture(page);
  await page.goto('/cashflow/receivables');
  await page.getByRole('button',{name:'Add Balance',exact:true}).click();
  let drawer=page.getByRole('dialog',{name:'Add Balance to Collect'});
  await drawer.getByLabel('Customer / Source',{exact:true}).fill('Synthetic New Balance');
  await drawer.getByLabel('Total Amount',{exact:true}).fill('500.25');
  await drawer.getByLabel('Type',{exact:true}).selectOption('event_balance');
  await drawer.getByLabel('Due Date',{exact:true}).fill('2027-01-01');
  await drawer.getByLabel('Notes',{exact:true}).fill('Reviewed synthetic note');
  await drawer.getByRole('button',{name:'Save Balance',exact:true}).click();
  await expect(page.getByText('Balance saved.',{exact:true})).toBeVisible();
  await expect(page.getByText('Synthetic New Balance',{exact:true})).toBeVisible();
  await expect(drawer).toHaveCount(0);
  expect(data.mutations[0].payload).toMatchObject({source_type:null,source_id:null,counterparty_name:'Synthetic New Balance',receivable_type:'event_balance',gross_amount:500.25,amount_collected:0,status:'open',due_date:'2027-01-01',notes:'Reviewed synthetic note',bir_include:false});
  await page.getByRole('row').filter({hasText:data.sourceRow.counterparty_name}).getByRole('button',{name:'Edit',exact:true}).click();
  drawer=page.getByRole('dialog',{name:'Edit Balance'});
  await expect(drawer).toBeVisible();
  await drawer.getByLabel('Notes',{exact:true}).fill('Reviewed synthetic note only');
  await drawer.getByRole('button',{name:'Update Balance',exact:true}).click();
  await expect(page.getByText('Balance updated.',{exact:true})).toBeVisible();
  expect(data.mutations).toHaveLength(2);
  expect(data.mutations[1].payload).toMatchObject({source_type:'pos_room_charge',source_id:45,counterparty_name:data.sourceRow.counterparty_name,gross_amount:1234.56,amount_collected:100,status:'partial',bir_include:true,notes:'Reviewed synthetic note only'});
  const row=page.getByRole('row').filter({hasText:data.sourceRow.counterparty_name});
  await row.getByRole('button',{name:'Collect',exact:true}).click();
  const payment=page.locator('.modal-backdrop');
  await expect(payment.getByRole('heading',{name:'Receive Payment'})).toBeVisible();
  await expect(payment.getByLabel('Amount',{exact:true})).toHaveValue('1134.56');
  await payment.getByRole('button',{name:'Close',exact:true}).click();
  await row.locator('summary').click();
  await expect(row.getByRole('button',{name:'Write off',exact:true})).toBeVisible();
  await expect(row.getByRole('button',{name:'Reverse payment',exact:true})).toBeVisible();
  const settled=page.getByRole('row').filter({hasText:'Synthetic Settled Account'});
  await settled.locator('summary').click();
  await expect(settled.getByRole('button',{name:'Reopen',exact:true})).toBeVisible();
  expect(data.mutations).toHaveLength(2);
});

test('view-only receivables do not expose new, collect, edit, or destructive actions',async ({page})=>{
  const data=await fixture(page,['cashflow.view']);
  await page.goto('/cashflow/receivables');
  await expect(page.getByText(data.sourceRow.counterparty_name,{exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'Add Balance',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Collect',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'Edit',exact:true})).toHaveCount(0);
  await expect(page.getByText('Read only',{exact:true})).toHaveCount(2);
  expect(data.mutations).toEqual([]);
});
