const {test,expect}=require('@playwright/test');

for(const task of ['count','receipt','opening']){
  test('cash action stays with its selected record — '+task,async({page},info)=>{
    const staff=task==='opening';
    const path=task==='receipt'?'/daily-cash-entry':'/cash-custody';
    const entries=Array.from({length:24},(_,i)=>({
      id:i+1, label:'Pool Money',actor:'Fictional operator '+i,staff:'Fictional operator '+i,
      business_date:'2026-12-28',date:'2026-12-28',status:task==='receipt'?'pending_approval':'Awaiting owner review',
      opening:'100.00',closing:'250.00',opened_at:'2026-12-28T00:00:00Z',closed_at:'2026-12-28T08:00:00Z',
      account_label:'Pool Money',category_label:'Admission',amount:'150.00',receipt_no:'TEST-'+i
    }));
    const boxes=['Reception Drawer','Vault','Pool Money','Chiller'].map(label=>({key:label,label,state:'Ready'}));
    const unexpected=[];
    await page.route('**/api/**',route=>{
      const request=route.request(),url=new URL(request.url()).pathname;
      if(request.method()!=='GET') unexpected.push(url);
      if(url==='/api/auth/me')return route.fulfill({json:{id:11,username:'fictional',role:staff?'staff':'owner',permissions:[]}});
      if(url==='/api'+path+'/today')return route.fulfill({json:{mode:staff?'staff':'owner',business_date:'2026-12-28',boxes,entries:staff?[]:entries,categories:[]}});
      if(/bank|balance|ledger|cashflow/.test(url))unexpected.push(url);
      return route.fulfill({status:404,json:{}});
    });
    await page.setViewportSize({width:390,height:844});
    await page.goto(path);
    const buttons=page.getByRole('button',{name:staff?'Opening count: Reception Drawer':task==='receipt'?'Review':'Review: Pool Money',exact:true});
    const action=buttons.first();
    await action.click();
    const form=page.locator('main form');
    await expect(form).toHaveCount(1);
    const title=form.getByRole('heading');
    await expect(title).toBeInViewport();
    await expect(title).toBeFocused();
    await page.screenshot({path:info.outputPath(task+'-390.png')});
    await expect(action.locator('xpath=ancestor::article').locator('form')).toHaveCount(1);
    if(staff){
      await expect(page.getByText('Open cash reconciliation')).toHaveCount(0);
      await expect(page.locator('main')).not.toContainText(/expected balance|bank balance|owner review/i);
    }else{
      await expect(form.getByLabel('Decision')).toHaveValue('');
    }
    for(const [width,height] of [[390,844],[768,1024],[1536,864],[1920,1080]]){
      await page.setViewportSize({width,height});
      expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await expect(title).toBeInViewport();
      if(width===1536)await page.screenshot({path:info.outputPath(task+'-1536.png')});
    }
    const note=form.getByLabel(staff?'Opening note':'Review reason');
    await note.fill('Fictional check');
    await action.click();
    await expect(note).toHaveValue('Fictional check');
    await form.getByRole('button',{name:'Cancel'}).click();
    await expect(action).toBeFocused();
    await expect(form).toHaveCount(0);
    if(!staff){
      await buttons.nth(2).click();
      await expect(page.locator('main article').filter({has:page.locator('form')})).toContainText('Fictional operator 2');
    }
    expect(unexpected).toEqual([]);
  });
}
