import assert from 'node:assert/strict';
import {test} from 'node:test';
import {profileTabMetadata,diagnoseProfileTabs,focusObservedWindow} from './xhs_tab_diagnostics.mjs';
const row=(id,url,active=true)=>({id,windowId:4,url,active,title:'must be omitted',privateExtra:'omit'});
test('background public tabs and verification tabs retain actual identity without content proof',()=>{
  const out=profileTabMetadata([row(1,'https://www.xiaohongshu.com/explore',false),
    row(2,'https://www.xiaohongshu.com/website-login/captcha?redirectPath=%2Fexplore')]);
  assert.equal(out.tabs[0].active,false);assert.equal(out.tabs[1].pageKind,'verification_page');
  assert.equal(out.tabs[0].pageContentRead,false);assert.equal(out.tabs[1].verificationCompleted,false);
  assert.equal(out.tabSelectionSubmitted,false);assert.equal(out.windowFocusRequested,false);
  assert.equal(JSON.stringify(out).includes('must be omitted'),false);assert.equal(JSON.stringify(out).includes('privateExtra'),false);
});
test('private service routes are withheld and empty discovery does not authorize collection',()=>{
  const out=profileTabMetadata([row(1,'https://www.xiaohongshu.com/message')]);
  assert.equal(out.tabs.length,0);assert.equal(out.withheldTabCount,1);
  assert.equal(out.collectionPermitted,false);assert.equal(profileTabMetadata([]).tabs.length,0);
});
test('foreign origins, credentials, malformed native IDs and ambiguous responses fail closed',()=>{
  for(const value of [null,new Array(129).fill({}),[row(1,'https://example.invalid/explore')],
    [row(1,'https://secret@www.xiaohongshu.com/explore')],
    [{...row(1,'https://www.xiaohongshu.com/explore'),active:'true'}],
    [{...row(1,'https://www.xiaohongshu.com/explore'),windowId:-1}],
    [row(1,'https://www.xiaohongshu.com/explore'),row(1,'https://www.xiaohongshu.com/explore')]])
    assert.throws(()=>profileTabMetadata(value));
});
test('only the specified profile and public service metadata query are submitted',async()=>{
  const calls=[];const send=async(action,args)=>{calls.push({action,args});return [];};
  await diagnoseProfileTabs(send,'synthetic-profile');
  assert.deepEqual(calls,[{action:'chrome-call',args:{contextId:'synthetic-profile',chromeMethod:'tabs.query',
    chromeArgs:[{url:'https://www.xiaohongshu.com/*'}]}}]);
  await assert.rejects(()=>diagnoseProfileTabs(send,''),/EXPLICIT_BINDING/);assert.equal(calls.length,1);
});
test('focus acts on the exact observed window once and never navigates or closes a verification tab',async()=>{
  const native=row(7,'https://www.xiaohongshu.com/website-login/captcha');
  const calls=[];let focused=false;
  const send=async(_,c)=>{calls.push(c);if(c.chromeMethod==='tabs.get')return native;
    if(c.chromeMethod==='windows.get')return {id:4,focused,state:'normal'};
    if(c.chromeMethod==='windows.update'){assert.deepEqual(c.chromeArgs,[4,{focused:true}]);focused=true;return {};}
    throw new Error('unexpected command');};
  const out=await focusObservedWindow(send,'synthetic-profile',{tabId:7,windowId:4,url:native.url,active:true});
  assert.equal(out.focused,true);assert.equal(out.collectionPermitted,false);assert.equal(out.pageContentRead,false);
  assert.equal(calls.filter(c=>c.chromeMethod==='windows.update').length,1);
  assert.equal(calls.some(c=>/tabs\.(update|remove|create)|navigate/.test(c.chromeMethod)),false);
});
test('changed target or minimized window is rejected before a focus write',async()=>{
  const target={tabId:7,windowId:4,url:'https://www.xiaohongshu.com/explore',active:true};
  for(const which of ['changed','minimized']) {
    const writes=[];const send=async(_,c)=>{
      if(c.chromeMethod==='tabs.get')return {...row(7,target.url),...(which==='changed'?{url:'https://www.xiaohongshu.com/explore/111111111111111111111111'}:{})};
      if(c.chromeMethod==='windows.get')return {id:4,focused:false,state:'minimized'};
      writes.push(c);throw new Error('write not allowed');};
    await assert.rejects(()=>focusObservedWindow(send,'synthetic-profile',target));assert.equal(writes.length,0);
  }
});
