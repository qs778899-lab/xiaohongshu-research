// Synthetic SDK route checks; no browser, account, daemon or network.
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {boundWindowMode, executeBoundDom, captureBoundScreenshot,readingStateExpression} from './xhs_bridge_driver.mjs';
let checks=0;
assert.equal(boundWindowMode({}),'background');checks++;
for(const cfg of [{windowMode:'foreground'},{windowMode:'foreground',ownedWindowMode:true,surface:'browser'},
                  {windowMode:'other',ownedWindowMode:true}]) {
  assert.throws(()=>boundWindowMode(cfg),/AUTHORIZATION_REQUIRED/);checks++;
}
const cfg={tab:'A'.repeat(32),contextId:'synthetic',session:'xhs-detail',uid:'1'.repeat(24),
  windowMode:'foreground',ownedWindowMode:true};
{
  const calls=[];
  const result=await executeBoundDom(async(action,p)=>{
    calls.push({action,...p});return {page:cfg.tab,data:{visible:true}};
  },cfg,'synthetic guarded DOM expression');
  assert.equal(result.page,cfg.tab);assert.equal(calls[0].windowMode,'foreground');checks++;
}
{
  const calls=[];
  await captureBoundScreenshot(async(action,p)=>{
    calls.push({action,...p});return {page:cfg.tab,data:action==='screenshot'?'synthetic-png':
      {uid:cfg.uid,url:'https://www.xiaohongshu.com/explore/'+'2'.repeat(24),visible:true}};
  },cfg,'synthetic guard');
  assert.equal(calls.length,3);assert.ok(calls.every(c=>c.windowMode==='foreground'));checks++;
}
{
  await assert.rejects(()=>executeBoundDom(async()=>({page:'B'.repeat(32),data:{visible:true}}),cfg,'guard'),/TARGET_MISMATCH/);checks++;
}
for(const hidden of [false,true]) {
  const context={URL,location:{href:'https://www.xiaohongshu.com/explore/'+'2'.repeat(24)},
    performance:{timeOrigin:1000},document:{hidden,visibilityState:hidden?'hidden':'visible',
      querySelectorAll:s=>s==='a[href*="/user/profile/"]'?[{innerText:'我',href:'https://www.xiaohongshu.com/user/profile/'+cfg.uid}]:[]}};
  const state=vm.runInNewContext(readingStateExpression(cfg),context);
  assert.equal(state.visible,!hidden);assert.equal(state.documentTimeOrigin,1000);assert.equal(state.readOnly,true);checks++;
  context.document.querySelectorAll=()=>[];
  assert.equal(vm.runInNewContext(readingStateExpression(cfg),context).error,'IDENTITY_UNCONFIRMED');checks++;
}
console.log(`window routing: ${checks} checks passed`);
