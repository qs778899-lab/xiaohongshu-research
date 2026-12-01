// Synthetic rendered account lists; no Chrome, daemon or network.
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {renderedUsersDom,userExpression,executeUserAction} from './xhs_user_search.mjs';
const account='1'.repeat(24),cfg={page:'A'.repeat(32),uid:account,contextId:'synthetic-profile',
  session:'xhs-synthetic-search',query:'synthetic query',
  url:'https://www.xiaohongshu.com/search_result/?keyword=synthetic%20query&type=51',action:'capture'};
let checks=0;
function fixture(count=2,options={}) {
  const state={mode:options.mode||'用户',pending:null,clicks:[],scrolls:0};
  const element=(text='',extra={})=>({innerText:text,parentElement:null,
    getClientRects:()=>[{}],getBoundingClientRect:()=>({width:300,height:50}),style:{},...extra});
  const channels=['全部','图文','视频','用户'].map(label=>element(label,{
    classList:{contains:()=>state.mode===label},click:()=>{state.clicks.push(label);state.pending=label;}}));
  const root=element(),scope=element();root.parentElement=null;scope.parentElement=root;
  const rows=Array.from({length:count},(_,i)=>{
    const uid=(i+2).toString(16).padStart(24,'0');
    const link=element('Example learner '+i,{href:'https://www.xiaohongshu.com/user/profile/'+uid});
    const links=[link,...(options.doubleLink?[link]:[])];
    const row=element('Example learner '+i+'\nPublic education statement',{parentElement:scope,
      querySelectorAll:()=>links});
    if(options.ambiguous&&i===0)links.push(element('Other',{href:'https://www.xiaohongshu.com/user/profile/'+'f'.repeat(24)}));
    if(options.hidden&&i===0)row.style={display:'none'};
    if(options.zeroSize&&i===0)row.getBoundingClientRect=()=>({width:0,height:50});
    return row;
  });
  const end=element('- THE END -',{parentElement:root,...(options.hiddenEnd?{style:{display:'none'}}:{})});
  root.querySelectorAll=s=>s.includes('.loading')?(options.loading?[element('Loading')]:[]):options.end?[end]:[];
  const scroll=element('',{scrollTop:0,scrollHeight:4000,clientHeight:600,
    contains:e=>rows.includes(e),scrollTo(x,y){state.scrolls++;this.scrollTop=Math.min(y,3400);}});
  const me=element('我',{href:'https://www.xiaohongshu.com/user/profile/'+account});
  const document={hidden:options.documentHidden||false,visibilityState:options.documentHidden?'hidden':'visible',scrollingElement:scroll,
    querySelectorAll:s=>s==='.search-layout__top .channel'?channels:s==='.user-list-item'?rows:
      s==='a[href*="/user/profile/"]'?[me]:[]};
  Object.defineProperty(document,'body',{get(){throw new Error('UNSCOPED_PAGE_TEXT_READ');}});
  const context={document,window:{innerWidth:options.zeroViewport?0:800,innerHeight:600},location:{href:options.url||cfg.url},URL,
    getComputedStyle:e=>({display:'block',visibility:'visible',opacity:'1',overflowY:'visible',...e.style})};
  const run=action=>vm.runInNewContext(`(${renderedUsersDom.toString()})(${JSON.stringify({action})})`,context);
  return {state,rows,scroll,context,run,commit:()=>{state.mode=state.pending;state.pending=null;}};
}
{
  const f=fixture(75,{doubleLink:true,end:true});const r=f.run('capture');
  assert.equal(r.users.length,75,'User lists are not truncated at fifty');
  assert.equal(r.explicitEnd,true);assert.equal(r.semanticReviewed,false);assert.equal(r.noteSearchComplete,false);checks++;
}
{
  const f=fixture(2,{mode:'全部'});assert.equal(f.run('capture').error,'USER_SEARCH_MODE_UNCONFIRMED');
  const action=f.run('select_users');assert.equal(action.selectionSubmitted,true);
  assert.equal(action.selectionConfirmed,false);assert.deepEqual(Array.from(action.selected),['全部']);
  f.commit();assert.deepEqual(Array.from(f.run('state').selected),['用户']);
  assert.equal(f.run('select_users').selectionSubmitted,false);assert.deepEqual(f.state.clicks,['用户']);checks++;
}
for(const opt of [{hiddenEnd:true,end:true},{loading:true,end:true},{}]) {
  const f=fixture(2,opt);assert.equal(f.run('capture').explicitEnd,false);checks++;
}
{
  const r=fixture(0,{end:true}).run('capture');assert.equal(r.gap,'USER_RESULTS_EMPTY_OR_NOT_READY');
  assert.equal(r.explicitEnd,false,'An empty list or detached end is not exhaustion');checks++;
  const h=fixture(2,{hidden:true}).run('capture');assert.equal(h.users.length,1);checks++;
  const t=fixture(501,{end:true}).run('capture');assert.equal(t.rowsTruncated,true);assert.equal(t.explicitEnd,false);checks++;
  assert.equal(fixture(2,{ambiguous:true}).run('capture').error,'USER_SEARCH_ROW_PROFILE_UNCONFIRMED');checks++;
}
{
  const f=fixture();const r=f.run('advance');assert.equal(r.after.scrollTop,480);assert.equal(f.state.scrolls,1);
  f.scroll.scrollTop=3400;const bottom=f.run('advance');assert.equal(bottom.platformEndInferred,false);checks++;
}
for(const option of [{documentHidden:true},{url:'https://www.xiaohongshu.com/search_result/?keyword=other'},
                     {url:'https://www.xiaohongshu.com/website-login/captcha'}]) {
  const f=fixture(2,option);const r=vm.runInNewContext(userExpression(cfg),f.context);
  assert.ok(r.error);assert.equal(f.state.clicks.length,0);checks++;
}
{
  const f=fixture();const r=vm.runInNewContext(userExpression(cfg),f.context);
  assert.equal(r.uid,account);assert.equal(r.users.length,2);checks++;
}
{
  const f=fixture(2,{documentHidden:true});
  const r=vm.runInNewContext(userExpression({...cfg,backgroundText:true}),f.context);
  assert.equal(r.users.length,2);assert.equal(r.visibleBefore,false);assert.equal(r.visibleAfter,false);
  assert.equal(r.documentVisibilityState,'hidden');assert.equal(r.backgroundText,true);checks++;
  const denied=vm.runInNewContext(userExpression({...cfg,backgroundText:'true'}),f.context);
  assert.equal(denied.error,'TARGET_NOT_VISIBLE');checks++;
}
for(const opt of [{url:'https://www.xiaohongshu.com/search_result/?keyword=other'},
                  {url:'https://www.xiaohongshu.com/website-login/captcha'},{zeroViewport:true}]) {
  const f=fixture(2,{documentHidden:true,...opt});
  assert.ok(vm.runInNewContext(userExpression({...cfg,backgroundText:true}),f.context).error);
  assert.equal(f.state.clicks.length,0);checks++;
}
{
  const f=fixture(2,{documentHidden:true,zeroSize:true});
  const r=vm.runInNewContext(userExpression({...cfg,backgroundText:true}),f.context);
  assert.equal(r.users.length,1,'Background text cannot read a zero-sized row');checks++;
}
{
  let calls=0;
  const send=async(action,p)=>{calls++;assert.equal(action,'exec');assert.equal(p.page,cfg.page);
    assert.equal(p.contextId,cfg.contextId);assert.equal(p.windowMode,'foreground');
    return {page:cfg.page,data:{uid:account,url:cfg.url}};};
  assert.equal((await executeUserAction(send,cfg)).targetVerified,true);assert.equal(calls,1);checks++;
  await assert.rejects(()=>executeUserAction(async()=>({page:'B'.repeat(32),data:{uid:account}}),cfg),/EXEC_TARGET_MISMATCH/);checks++;
  await assert.rejects(()=>executeUserAction(async()=>({page:cfg.page,data:{uid:'2'.repeat(24)}}),cfg),/ACCOUNT_MISMATCH/);checks++;
  await executeUserAction(async(action,p)=>{
    assert.equal(p.windowMode,'background');return {page:cfg.page,data:{uid:account,url:cfg.url}};
  },{...cfg,backgroundText:true});checks++;
  for(const action of ['capture','advance','select_users','select_notes','state']) {
    await executeUserAction(async(kind,p)=>{
      assert.equal(p.windowMode,'foreground');return {page:cfg.page,data:{uid:account,url:cfg.url}};
    },{...cfg,action,backgroundText:true,windowMode:'foreground',ownedWindowMode:true});checks++;
  }
  for(const mode of ['foreground','other']) {
    let submitted=false;
    await assert.rejects(()=>executeUserAction(async()=>{submitted=true;},
      {...cfg,backgroundText:true,windowMode:mode}),/OWNED_FOREGROUND_AUTHORIZATION_REQUIRED/);
    assert.equal(submitted,false);checks++;
  }
}
console.log(`user search: ${checks} checks passed`);
