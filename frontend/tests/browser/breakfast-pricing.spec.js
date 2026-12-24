const {test,expect}=require('@playwright/test');
test('booking count is not a charge; included and priced variant totals are explicit',async({page})=>{
 let saved=[];
 await page.route('**/api/**',async route=>{
  const path=new URL(route.request().url()).pathname.replace(/\/$/,'');
  let body=[];
  if(path==='/api/auth/me') body={id:1,username:'synthetic-owner',role:'owner',permissions:['*']};
  if(path==='/api/auth/csrf') body={csrf_token:'fictional-csrf'};
  if(path==='/api/reservations/bookings') body=[{id:11,guest_name:'Demo Guest',breakfast_included:2}];
  if(path==='/api/menu/items') body=[{id:13,name:'Demo Pancakes',price:149}];
  if(path==='/api/menu/skus') body=[{id:14,menu_item_id:13,variant_name:'Large',price:199}];
  if(path==='/api/reservations/breakfast-logs'&&route.request().method()==='POST'){
   saved.push(route.request().postDataJSON()); body={id:99};
  }
  await route.fulfill({status:200,json:body});
 });
 await page.goto('/bookings');
 await page.getByRole('heading',{name:'Room Breakfast Posting'}).waitFor({timeout:15000});
 const form=page;
 await form.getByRole('combobox',{name:'Booking',exact:true}).selectOption('11');
 await form.getByRole('combobox',{name:'Menu Item',exact:true}).selectOption('13');
 await expect(form.getByRole('spinbutton',{name:'Charged Amount',exact:true})).toHaveValue('0');
 await expect(form.getByRole('combobox',{name:'Charge to Room',exact:true})).toBeDisabled();
 await form.getByRole('combobox',{name:'Breakfast Charge',exact:true}).selectOption('paid');
 await form.getByRole('spinbutton',{name:'Quantity',exact:true}).fill('2');
 await expect(form.getByRole('spinbutton',{name:'Charged Amount',exact:true})).toHaveValue('298');
 await form.getByRole('combobox',{name:'Variant (optional)',exact:true}).selectOption('14');
 await expect(form.getByRole('spinbutton',{name:'Charged Amount',exact:true})).toHaveValue('398');
 await expect(form.getByRole('spinbutton',{name:'Charged Amount',exact:true})).toHaveAttribute('readonly','');
 await form.getByRole('button',{name:'Post Breakfast Log'}).click();
 await expect.poll(()=>saved[0]).toMatchObject({booking_id:11,menu_item_id:13,sku_id:14,quantity:2,charge_mode:'paid',charged_amount:398,charge_to_room:false,auto_post_accounting:false});
});
