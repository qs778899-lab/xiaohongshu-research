// Synthetic exact-window focus; no daemon, browser, account or network.
import assert from 'node:assert/strict';
import {focusRegisteredWindow} from './xhs_window_restore.mjs';
const cfg={contextId:'synthetic-profile',session:'xhs-synthetic-detail',page:'A'.repeat(32),tabId:31,windowId:47,
  url:'https://www.xiaohongshu.com/explore/'+'2'.repeat(24),owned:true};
let checks=0;
function fixture(options={}) {
  const calls=[],tab={id:31,windowId:47,url:cfg.url,active:true,...options.tab};
  const win={id:47,state:'normal',focused:false,...options.window};
  let reads=0;
  const select=async(action,p)=>{
    calls.push({selection:true,...p});assert.equal(action,'tabs');
    assert.deepEqual(p,{op:'select',page:cfg.page,contextId:cfg.contextId,session:cfg.session,
      surface:'adapter',siteSession:'persistent',windowMode:'foreground'});
    if(options.unknown)throw new Error('COMMAND_OUTCOME_UNKNOWN');
    if(!options.ignoreFocus) {win.focused=true;if(win.state==='minimized')win.state='normal';}
    return {page:options.otherPage?'B'.repeat(32):cfg.page};
  };
  const send=async(action,p)=>{
    assert.equal(action,'chrome-call');assert.equal(p.contextId,cfg.contextId);
    calls.push(p);const [id,fields]=p.chromeArgs;
    if(p.chromeMethod==='tabs.get') {assert.equal(id,31);return {...tab,...(++reads>1?options.afterTab:{})};}
    if(p.chromeMethod==='windows.get') {assert.equal(id,47);assert.deepEqual(fields,{populate:false});return {...win};}
    throw new Error('UNPERMITTED_NATIVE_METHOD');
  };
  return {send,select,calls};
}
for(const state of ['normal','minimized','maximized','fullscreen']) {
  const f=fixture({window:{state}});const result=await focusRegisteredWindow(f.send,f.select,cfg);
  assert.equal(f.calls.filter(x=>x.selection).length,1);assert.equal(result.windowFocusConfirmed,true);
  assert.equal(result.pageVisibilityVerified,false,'Native focus alone never proves DOM visibility');
  assert.equal(result.navigationSubmitted,false);assert.equal(result.tabSelectionSubmitted,true);checks++;
}
{
  const f=fixture({window:{focused:true}});await focusRegisteredWindow(f.send,f.select,cfg);
  assert.equal(f.calls.filter(x=>x.selection).length,0);checks++;
}
for(const tab of [{id:32},{windowId:48},{url:cfg.url+'?changed=1'},{active:false}]) {
  const f=fixture({tab});await assert.rejects(()=>focusRegisteredWindow(f.send,f.select,cfg),/OWNED_WINDOW_TARGET_CHANGED/);
  assert.equal(f.calls.length,1);checks++;
}
for(const change of [{owned:false},{tabId:-1},{windowId:-1},{page:'other'},{contextId:''},{session:''},{url:cfg.url+'*'}]) {
  const f=fixture();await assert.rejects(()=>focusRegisteredWindow(f.send,f.select,{...cfg,...change}));
  assert.equal(f.calls.length,0);checks++;
}
{
  const f=fixture({afterTab:{windowId:48}});
  await assert.rejects(()=>focusRegisteredWindow(f.send,f.select,cfg),/OWNED_WINDOW_TARGET_CHANGED/);
  assert.equal(f.calls.filter(x=>x.selection).length,1);checks++;
}
{
  const f=fixture({unknown:true});await assert.rejects(()=>focusRegisteredWindow(f.send,f.select,cfg),/COMMAND_OUTCOME_UNKNOWN/);
  assert.equal(f.calls.filter(x=>x.selection).length,1,'An uncertain update is never replayed');checks++;
}
{
  const f=fixture({otherPage:true});await assert.rejects(()=>focusRegisteredWindow(f.send,f.select,cfg),/SELECTED_TARGET_MISMATCH/);checks++;
  const g=fixture({ignoreFocus:true});const r=await focusRegisteredWindow(g.send,g.select,cfg);
  assert.equal(r.windowFocusConfirmed,false);assert.equal(r.pageVisibilityVerified,false);checks++;
}
console.log(`window restore: ${checks} checks passed`);
