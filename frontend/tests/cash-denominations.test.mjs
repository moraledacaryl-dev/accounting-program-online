import {test} from 'node:test';
import assert from 'node:assert/strict';
import {countPHP,isPhysicalPHP} from '../lib/cashDenominations.mjs';
test('centavo safe total and separately counted 20 bills and coins',()=>{
  assert.deepEqual(countPHP({bill_20:'1',coin_20:'1',coin_025:'1',coin_001:'2'}),
    {counts:{bill_20:1,coin_20:1,coin_025:1,coin_001:2},total:'40.27'});
  assert.equal(countPHP({bill_20:'0'}).total,'0.00');
  for (const invalid of ['-1','1.2','1e2','1000000']) assert.equal(countPHP({bill_20:invalid}),null);
  assert.equal(countPHP({}),null);
  assert.ok(isPhysicalPHP({requires_physical_count:true,account_type:'cash_drawer',currency:'PHP'}));
  assert.ok(!isPhysicalPHP({requires_physical_count:true,account_type:'bank',currency:'PHP'}));
});
