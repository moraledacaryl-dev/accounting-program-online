const {test,expect}=require('@playwright/test');

for(const [width,height] of [[390,844],[1536,864]]){
  test('Pool Money rates and original review at '+width,async({page},info)=>{
    await page.setViewportSize({width,height});
    let owner=true, price=null;
    const day='2026-12-28', writes=[], entries=[];
    await page.route('**/api/**',route=>{
      const req=route.request(),path=new URL(req.url()).pathname;
      const id=owner?1:11;
      if(path==='/api/auth/me')return route.fulfill({json:{id,username:owner?'Fictional Owner':'Fictional Reception',role:owner?'owner':'staff',permissions:[]}});
      if(path==='/api/auth/csrf')return route.fulfill({json:{csrf_token:'fixture'}});
      if(!path.startsWith('/api/daily-cash-entry/'))return route.fulfill({status:404,json:{}});
      expect(req.headers()['x-daily-cash-operator']).toBe(String(id));
      if(path.endsWith('/today'))return route.fulfill({json:{
        business_date:day,entries,mode:owner?'owner':'staff',categories:[],
        accounts:[{key:'pool_money',label:'Pool Money',categories:[{key:'pool_sales',label:'Sales (Pool)',type:'Intake'}]}],
        pool_tariff:{current:price,...(owner?{revision:price?.revision??0,upcoming:[]}:{})},
      }});
      const body=req.postDataJSON();
      writes.push(body);
      if(owner&&path.endsWith('/owner/pool-tariff')){
        price={revision:8,effective_from:day,adult_centavos:15000,child_centavos:10000};
        return route.fulfill({json:{revision:8}});
      }
      if(!owner&&path.endsWith('/submit')){
        entries.push({...body,id:101,staff:'Fictional Reception',date:day,status:'pending_approval',category_label:'Sales (Pool)',
          account_label:'Pool Money',pool_tariff:{...price,kind:'discount',expected_centavos:25000,received_centavos:22500}});
        return route.fulfill({json:entries[0]});
      }
      return route.fulfill({status:403,json:{}});
    });
    async function capture(name){
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({path:info.outputPath('pool-'+name+'-'+width+'.png'),fullPage:true});
    }
    await page.goto('/daily-cash-entry');
    await page.getByText('Set rates',{exact:true}).click();
    await expect(page.getByLabel('Effective from')).toHaveValue('');
    await expect(page.getByLabel('Adult (PHP)')).toHaveValue('');
    await page.getByLabel('Effective from').fill(day);
    await page.getByLabel('Adult (PHP)').fill('150');
    await page.getByLabel('Child (PHP)').fill('100');
    await capture('settings');
    await page.getByRole('button',{name:'Save rates'}).click();
    await expect(page.getByText(/Pool rates saved/)).toBeVisible();
    expect(writes).toEqual([{effective_from:day,previous_revision:0,adult_centavos:15000,child_centavos:10000}]);
    owner=false;
    await page.reload();
    await page.getByLabel('Cash account').selectOption('pool_money');
    await page.getByLabel('Category').selectOption('pool_sales');
    await expect(page.getByText('Set rates',{exact:true})).toHaveCount(0);
    await page.getByLabel('Receipt / voucher number').fill('TEST-RATE');
    await page.getByLabel('Paid adults').fill('1');
    await expect(page.getByText(/Standard total/)).toHaveCount(0);
    await page.getByLabel('Paid children').fill('1');
    await expect(page.getByText('Standard total ₱250.00')).toBeVisible();
    await expect(page.getByLabel('Cash received (PHP)')).toHaveValue('');
    await page.getByLabel('Cash received (PHP)').fill('225');
    await page.getByLabel('Short note').fill('Fictional discount voucher');
    const submit=page.getByRole('button',{name:'Save for owner review'});
    await submit.click();
    expect(writes).toHaveLength(1);
    await page.getByLabel('Reason for difference').selectOption('discount');
    await capture('entry');
    await submit.click();
    await expect(page.getByText(/Receipt saved/)).toBeVisible();
    expect(writes[1]).toMatchObject({tariff_revision:8,tariff_exception:'discount',amount:'225',pool_adults:1,pool_children:1});
    owner=true;
    price={...price,revision:9,adult_centavos:16000};
    await page.reload();
    await expect(page.getByText(/Adult ₱150.00.*Discount reported/)).toBeVisible();
    await page.getByRole('button',{name:'Review',exact:true}).click();
    await page.getByLabel('Decision').selectOption('approve');
    for(const label of ['Actual receipt number','Actual amount (PHP)','Verified paid adults','Verified paid children']){
      await expect(page.getByLabel(label)).toHaveValue('');
    }
    await capture('review');
    expect(writes).toHaveLength(2);
  });
}
