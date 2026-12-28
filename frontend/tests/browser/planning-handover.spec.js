const {test,expect} = require('@playwright/test');

for (const [name,width,height,scale] of [['workstation',1536,864,1.25],['tablet',768,1024,1]]) {
  test.describe(name, () => {
    test.use({viewport:{width,height},deviceScaleFactor:scale});
    test('account recheck protects a draft and a different operator cannot save it',async ({page},info)=>{
      let active=101;
      let offline=false;
      const operators=[];
      const writes=[];
      await page.route('**/api/**',route=>{
        const request=route.request(), path=new URL(request.url()).pathname;
        if (path==='/api/auth/me') return route.fulfill(offline ? {status:503,json:{}} :
          {json:{id:active,username:'fixture',full_name:active===101?'Alex Rivera':'Sam Torres',role:'staff',permissions:[]}});
        if (path==='/api/auth/csrf') return route.fulfill({json:{csrf_token:'fixture-only'}});
        if (!path.startsWith('/api/breakfast/staff-planning/')) return route.fulfill({status:404,json:{}});
        const operator=request.headers()['x-planning-operator'];
        operators.push(operator);
        if (request.method()==='PUT') writes.push(operator);
        if (String(active)!==operator) return route.fulfill({status:409,json:{detail:'Account changed. Reopen breakfast choices.'}});
        const day=path.split('/').pop();
        if (!path.includes('/201/')) return route.fulfill({json:{service_date:day,rooms:[
          {booking_id:201,confirmed:true,room_name:'Fixture room',included_count:1,used_slots:[]},
        ]}});
        return route.fulfill({json:{plans:[],catalog:{meals:[{catalog_item_id:1,name:'Toast'}],drinks:{sikwate:'Sikwate'}}}});
      });
      await page.goto('/breakfast-planning');
      await expect(page.getByText('Alex Rivera',{exact:true})).toBeVisible();
      await page.getByLabel('Room',{exact:true}).selectOption('201');
      await page.getByLabel('Meal for guest 1').selectOption('1');
      await page.getByLabel('Drink for guest 1').selectOption('sikwate');
      const save=page.getByRole('button',{name:'Save choice'});
      await expect(save).toBeEnabled();
      await expect(page.locator('.sidebar,.section-navigation')).toHaveCount(0);
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
      await info.attach('planning-'+name,{body:await page.screenshot({animations:'disabled'}),contentType:'image/png'});
      offline=true;
      await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
      await expect(page.getByText('Could not check this account.')).toBeVisible();
      await expect(save).toBeHidden();
      offline=false;
      await page.getByRole('button',{name:'Check again'}).click();
      await expect(save).toBeEnabled();
      await expect(page.getByLabel('Drink for guest 1')).toHaveValue('sikwate');
      active=102;
      await save.click();
      await expect(page.getByText('Account changed. Reopen breakfast choices.')).toBeVisible();
      await expect(save).toHaveCount(0);
      expect(writes).toEqual(['101']);
      expect(operators.every(operator=>operator==='101')).toBe(true);
      await page.getByRole('button',{name:'Reopen breakfast choices'}).click();
      await expect(page.getByText('Sam Torres',{exact:true})).toBeVisible();
      await expect(page.getByLabel('Room',{exact:true})).toHaveValue('');
      await expect(save).toHaveCount(0);
    });
  });
}
