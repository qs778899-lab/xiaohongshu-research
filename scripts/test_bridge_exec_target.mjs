// Offline real helper and real dispatch-function checks; no browser connection.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {pathToFileURL} from 'node:url';
import {executeBoundDom,captureBoundScreenshot,publicUrl,requirePinnedProfile,
  buildProfileHeaderExpression,inspectDom,selectResults,scrollDiagnoseDom,scrollDiagnosticGuardArgs,requireScrollDiagnosticTarget,commentMediaStateDom,commentStructureDom,carouselDom,advanceDom} from './xhs_bridge_driver.mjs';

import {connectorStatus} from './xhs_connector_health.mjs';

const target='A'.repeat(32),other='B'.repeat(32),uid='1'.repeat(24),note='2'.repeat(24);
const url='https://www.xiaohongshu.com/explore/'+note;
const base={tab:target,contextId:'synthetic-profile',session:'xhs-synthetic-detail',uid,
  extensionVersion:'1.0.26',packageRoot:'/synthetic-pinned-opencli',expectedPath:'/explore/'+note,url};
const good={uid,url,visible:true};
let checks=0;
{
  const calls=[],data={body:'actual synthetic body',results:[{commentId:'3'.repeat(24),text:'complete text'}]};
  const result=await executeBoundDom(async(action,params)=>{calls.push({action,params});return {page:target,data};},base,'unchanged expression');
  assert.equal(result.data,data);assert.equal(result.page,target);assert.equal(calls.length,1);
  assert.equal(calls[0].action,'exec');assert.deepEqual(calls[0].params,{code:'unchanged expression',
    contextId:base.contextId,session:base.session,page:target,surface:'adapter',siteSession:'persistent',windowMode:'background'});
  checks++;
}
for(const actual of [undefined,null,77,'77','bad',other,target.toLowerCase()]) {
  let calls=0,readData=false;
  const returned={page:actual};Object.defineProperty(returned,'data',{get(){readData=true;throw new Error('UNBOUND_DATA_READ');}});
  await assert.rejects(()=>executeBoundDom(async()=>{calls++;return returned;},{...base,action:'comment_media_open'},'click exactly once'),
    error=>/^EXEC_TARGET_(MISMATCH|IDENTITY_UNCONFIRMED)$/.test(error.message) && JSON.parse(error.detail).noAutomaticReplay);
  assert.equal(calls,1);assert.equal(readData,false);checks++;
}
{
  let calls=0;
  await assert.rejects(()=>executeBoundDom(async()=>{calls++;},{...base,tab:77},'code'),/EXEC_REGISTERED_TARGET_REQUIRED/);
  assert.equal(calls,0);checks++;
}
{
  let calls=0;
  await assert.rejects(()=>executeBoundDom(async()=>{calls++;throw new Error('command_result_unknown');},base,'click'),/command_result_unknown/);
  assert.equal(calls,1);checks++;
}

// Evaluate the actual dispatch function with only its imports substituted.
// Fake Page.evaluateOnce throws so an unconverted call site cannot pass.
const source=fs.readFileSync(new URL('./xhs_bridge_driver.mjs',import.meta.url),'utf8');
let mainCode=source.slice(source.indexOf('async function main(cfg) {'),source.indexOf('\nasync function respond(cfg) {'));
mainCode=mainCode.replace("const load = p => import(pathToFileURL(path.join(pkg,'dist/src',p)).href);",'const load=globalThis.fixtureLoad;')
  .replaceAll("const adapter=await import(pathToFileURL(path.join(pkg,'clis/xiaohongshu/comments.js')).href);",'const adapter=globalThis.fixtureAdapter;');
assert.ok(!mainCode.includes('await page.evaluateOnce('));
const domSource=fn=>`(function(opts){const selectResults=${selectResults.toString()};return (${fn.toString()})(opts);})`;
const invoke=async(action,options={})=>{
  const calls=[],pageCalls=[];
  const fakePage={tabs:async()=>[{page:target,url}],setActivePage:value=>pageCalls.push(['bind',value]),
    evaluateOnce:()=>{throw new Error('UNBOUND_EVALUATE_USED');},selectTab:async value=>pageCalls.push(['select',value])};
  const command=async(type,params)=>{
    calls.push({type,params});const n=calls.length;
    if(options.throwAt===n)throw new Error(options.throwMessage || 'command_result_unknown');
    return {page:options.wrongAt===n?other:options.missingAt===n?undefined:target,
      data:options.errorAt===n?{error:options.guardError}:n===1?good:options.data ?? {body:'body',results:[],deepCoverage:{rootPaginationState:'pending'}}};
  };
  const modules={
    'browser/daemon-transport.js':{requestDaemon:async()=>({ok:true,json:async()=>({daemonVersion:'2.0.2',profiles:[{contextId:base.contextId,extensionVersion:'1.0.26'}]})})},
    'browser/daemon-client.js':{setDaemonCommandTimeoutSeconds:()=>{},sendCommandFull:command},
    'browser/daemon-lifecycle.js':{daemonLifecycleHooks:{}},
    'browser/utils.js':{buildEvaluateExpression:code=>code},
    'browser/bridge.js':{BrowserBridge:class{async connect(){return fakePage;}async close(){pageCalls.push(['close-reference']);}}}
  };
  const context={fs:{readFileSync:()=>JSON.stringify({name:'@jackwener/opencli',version:'2.0.2'})},path,pathToFileURL,URL,
    publicUrl,requirePinnedProfile,executeBoundDom,captureBoundScreenshot,domSource,buildProfileHeaderExpression,inspectDom,commentMediaStateDom,commentStructureDom,connectorStatus,
    scrollDiagnoseDom,scrollDiagnosticGuardArgs,requireScrollDiagnosticTarget,carouselDom,advanceDom,buildDeepExtractor:()=>'(synthetic bounded deep expression)',
    fixtureAdapter:{buildCommentsExtractJs:()=>{}},fixtureLoad:async name=>{assert.ok(name in modules,name);return modules[name];}};
  vm.createContext(context);vm.runInContext(mainCode+';globalThis.run=main;',context);
  try {return {result:await context.run({...base,action,...options.cfg}),calls,pageCalls};}
  catch(error){return {error,calls,pageCalls};}
};
for(const action of ['identity','capture','deep','comment_diagnose','comment_media_state','comment_media_focus','comment_media_open','comment_media_viewer_state','media_state','media_select','advance','reload','scroll_diagnose']) {
  const options=action==='scroll_diagnose'?{cfg:{stage:'search',query:'synthetic',expectedPath:'/search_result'}}:action==='comment_diagnose'?{cfg:{stage:'body'}}:{};
  const result=await invoke(action,options);assert.equal(result.error,undefined,action+': '+result.error);
  assert.equal(result.calls.length,action==='identity'?1:2,action+' adds no browser call');
  assert.ok(result.calls.every(x=>x.type==='exec' && x.params.page===target && x.params.contextId===base.contextId));
  if(action==='identity')assert.equal(result.result.page,target);
  checks++;
}
for(const action of ['capture','deep','comment_diagnose','comment_media_state','comment_media_viewer_state']) {
  const result=await invoke(action,{wrongAt:2,data:{secret:'MUST_NOT_RETURN'},...(action==='comment_diagnose'?{cfg:{stage:'body'}}:{})});
  assert.equal(result.error.message,'EXEC_TARGET_MISMATCH');assert.equal(result.result,undefined);
  assert.equal(result.calls.length,2);assert.ok(!JSON.stringify(result.error).includes('MUST_NOT_RETURN'));checks++;
}
for(const action of ['identity','capture','deep','navigate']) {
  const result=await invoke(action,{cfg:{surface:'browser'}});
  assert.equal(result.error,undefined,action+': '+result.error);
  assert.ok(result.calls.length>0);
  assert.ok(result.calls.every(x=>x.params.surface==='browser' && x.params.page===target));
  checks++;
}
for(const action of ['create','close']) {
  const result=await invoke(action,{cfg:{surface:'browser'}});
  assert.match(result.error.message,/USER_TAB_(CREATE|CLOSE)_NOT_ALLOWED/);
  checks++;
}
for(const action of ['comment_media_focus','comment_media_open']) {
  const result=await invoke(action,{wrongAt:2,data:{interactionSubmitted:true,secret:'MUST_NOT_RETURN'}});
  assert.equal(result.error.message,'COMMAND_OUTCOME_UNKNOWN');assert.equal(result.result,undefined);
  assert.equal(result.calls.length,2,'one guard plus one interaction, no retry');
  assert.equal(JSON.parse(result.error.detail).actualPage,other);checks++;
}
{
  const result=await invoke('identity',{missingAt:1});
  assert.equal(result.error.message,'EXEC_TARGET_IDENTITY_UNCONFIRMED');assert.equal(result.result,undefined);checks++;
}
for(const guardError of ['ACCOUNT_MISMATCH','ACCESS_STOP']) {
  const result=await invoke('capture',{errorAt:1,guardError});assert.equal(result.error.message,guardError);
  assert.equal(result.calls.length,1);assert.equal(result.result,undefined);checks++;
}
{
  const data={body:'unchanged payload',results:[{commentId:'3'.repeat(24),text:'full comment'}],deepCoverage:{rootPaginationState:'pending'}};
  const result=await invoke('capture',{data});assert.equal(result.result,data,'validated data shape/object remains unchanged');checks++;
}

// Author diagnostics use the bound page and do not interact with it.
const authorCfg={stage:'author',expectedPath:'/user/profile/'+ 'c'.repeat(24)};
for(const surface of ['adapter','browser']) {
 const v=await invoke('scroll_diagnose',{cfg:{...authorCfg,surface}});
 assert.equal(v.error,undefined);
 assert.equal(v.calls.length,2);
 assert.match(v.calls[1].params.code,/"includeListingText":false/);
 assert.ok(v.calls.every(x=>x.type==='exec' && x.params.page===target && x.params.surface===surface));
 assert.deepEqual(v.pageCalls,[['bind',target],['close-reference']]);
 checks++;
}
for(const options of [{wrongAt:2},{missingAt:2},{throwAt:2}]) {
 const v=await invoke('scroll_diagnose',{...options,cfg:authorCfg});
 assert.ok(v.error);assert.equal(v.result,undefined);assert.equal(v.calls.length,2);
 assert.deepEqual(v.pageCalls,[['bind',target],['close-reference']]);checks++;
}
for(const guardError of ['ACCOUNT_MISMATCH','ACCESS_STOP','TARGET_MISMATCH']) {
 const v=await invoke('scroll_diagnose',{cfg:authorCfg,errorAt:2,guardError});
 assert.equal(v.result.error,guardError);assert.equal(v.calls.length,2);
 assert.deepEqual(v.pageCalls,[['bind',target],['close-reference']]);checks++;
}
for(const [cfg,error] of [[{stage:'search',expectedPath:'/search_result',query:' '},'QUERY_TARGET_REQUIRED'],[{stage:'body',expectedPath:'/explore/'+note},'QUERY_TARGET_REQUIRED'],[{stage:'author',expectedPath:'/user/profile/'+ 'c'.repeat(24)+'/note'},'AUTHOR_TARGET_REQUIRED']]) {
 const v=await invoke('scroll_diagnose',{cfg});assert.equal(v.error.message,error);assert.equal(v.calls.length,1);checks++;
}
for(const options of [{},{wrongAt:2},{missingAt:2},{errorAt:1,guardError:'ACCESS_STOP'}]) {
 const v=await invoke('profile_header',{...options,cfg:{profileId:'c'.repeat(24),expectedPath:'/user/profile/'+ 'c'.repeat(24),backgroundText:true}});
 if(options.errorAt) {assert.equal(v.error.message,'ACCESS_STOP');assert.equal(v.calls.length,1);}
 else if(options.wrongAt || options.missingAt) {assert.match(v.error.message,/EXEC_TARGET_/);assert.equal(v.result,undefined);}
 else {assert.equal(v.error,undefined);assert.equal(v.calls.length,2);assert.match(v.calls[1].params.code,/public_profile_header/);}
 assert.deepEqual(v.pageCalls,[['bind',target],['close-reference']]);checks++;
}
{
 const v=await invoke('profile_header',{cfg:{profileId:'c'.repeat(24),expectedPath:'/explore/'+note}});
 assert.equal(v.error.message,'PROFILE_TARGET_REQUIRED');assert.equal(v.calls.length,1);checks++;
}
// The actual dispatcher must inline both the initial and post-anchor guards.
{
 const v=await invoke('advance',{cfg:{stage:'author',anchor:'a'.repeat(24),resumeTop:900}});
 assert.equal(v.error,undefined);assert.equal(v.calls.length,2);
 const code=v.calls[1].params.code;
 assert.ok(!code.includes('GUARD(opts)'),'no unresolved guard after serialization');
 assert.equal((code.match(/function inspectDom\(/g) || []).length,2,'both interaction guards are serialized');
 new vm.Script(code);checks++;
}
console.log(`PASS: bound DOM exec checks, including author diagnostics: ${checks}`);
