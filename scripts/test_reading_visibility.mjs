import assert from 'node:assert/strict';
import {revealBoundPage} from './xhs_reading_visibility.mjs';
const cfg={owned:true,windowMode:'foreground',page:'A'.repeat(32),uid:'1'.repeat(24),
  url:'https://www.xiaohongshu.com/explore/'+'2'.repeat(24),contextId:'synthetic',session:'xhs-detail',
  helperSession:'xhs-focus-'+'3'.repeat(40)};
const helperPage='B'.repeat(32);let checks=0;
const fixture=(change={})=>{
  const calls=[];let observations=0;
  const send=async(action,p)=>{
    calls.push({action,...p});assert.equal(p.contextId,cfg.contextId);assert.equal(p.windowMode,'foreground');
    assert.equal(action==='tabs'||action==='exec',true);
    if(action==='exec') {
      assert.equal(p.page,cfg.page);assert.equal(p.session,cfg.session);observations++;
      return {page:cfg.page,data:{uid:cfg.uid,url:cfg.url,visible:observations>1,
        ...(observations===1?change.before:change.after)}};
    }
    if(p.op==='select') {assert.equal(p.page,cfg.page);return {page:change.selectedPage||cfg.page,data:{selected:true}};}
    assert.equal(p.session,cfg.helperSession);
    if(p.op==='list')return {data:change.existing||[]};
    if(p.op==='new') {
      assert.equal(p.url,undefined);assert.equal(p.page,undefined);
      if(change.createError)throw new Error(change.createError);
      return {page:helperPage,data:{url:'about:blank'}};
    }
    assert.equal(p.op,'close');assert.equal(p.page,helperPage);
    if(change.closeError)throw new Error(change.closeError);
    return {data:{closed:helperPage}};
  };
  return {calls,send};
};
{
  const f=fixture();const r=await revealBoundPage(f.send,cfg);
  assert.equal(r.revealed,cfg.page);assert.equal(r.helperClosed,true);assert.equal(r.visibleAfter,true);
  assert.deepEqual(f.calls.map(c=>c.op||c.action),['exec','list','new','select','exec','close']);checks++;
}
for(const patch of [{owned:false},{windowMode:'background'},{page:'unbound'},{helperSession:'unscoped'}]) {
  const f=fixture();await assert.rejects(()=>revealBoundPage(f.send,{...cfg,...patch}),/AUTHORIZATION_REQUIRED/);
  assert.equal(f.calls.length,0);checks++;
}
for(const [change,code] of [[{before:{uid:'9'.repeat(24)}},'ACCOUNT_MISMATCH'],
                          [{before:{url:cfg.url+'?changed'}},'TARGET_CHANGE'],
                          [{before:{error:'ACCESS_STOP'}},'ACCESS_STOP']]) {
  const f=fixture(change);await assert.rejects(()=>revealBoundPage(f.send,cfg),new RegExp(code));
  assert.equal(f.calls.length,1);checks++;
}
{
  const f=fixture({existing:[{page:helperPage}]});
  await assert.rejects(()=>revealBoundPage(f.send,cfg),/ALREADY_EXISTS/);
  assert.equal(f.calls.some(c=>c.op==='new'),false);checks++;
}
for(const change of [{selectedPage:'C'.repeat(32)},{after:{url:cfg.url+'?changed'}}]) {
  const f=fixture(change);await assert.rejects(()=>revealBoundPage(f.send,cfg));
  assert.equal(f.calls.filter(c=>c.op==='close').length,1);checks++;
}
{
  const f=fixture({createError:'COMMAND_OUTCOME_UNKNOWN'});
  await assert.rejects(()=>revealBoundPage(f.send,cfg),/OUTCOME_UNKNOWN/);
  assert.equal(f.calls.filter(c=>c.op==='new').length,1);assert.equal(f.calls.some(c=>c.op==='close'),false);checks++;
}
{
  const f=fixture({closeError:'COMMAND_OUTCOME_UNKNOWN'});
  await assert.rejects(()=>revealBoundPage(f.send,cfg),/OUTCOME_UNKNOWN/);
  assert.equal(f.calls.filter(c=>c.op==='close').length,1);checks++;
}
console.log(`owned reading reveal: ${checks} checks passed`);
