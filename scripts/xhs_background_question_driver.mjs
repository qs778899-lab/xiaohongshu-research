// Fixed background-only extension transport. This entry has no arbitrary eval input.
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {questionDom} from './xhs_background_question_dom.mjs';
import {requirePinnedProfile,executeBoundDom} from './xhs_bridge_driver.mjs';
import {connectorStatus} from './xhs_connector_health.mjs';

export async function run(cfg) {
  if(cfg.windowMode && cfg.windowMode!=='background' || cfg.surface ||
    !['probe','fill','submit'].includes(cfg.action)||!/^xhs-[\w-]+$/.test(cfg.session||'')||
    !/^[A-Fa-f0-9]{32}$/.test(cfg.tab||'')||!/^\w[\w-]*$/.test(cfg.contextId||'')||
    ![cfg.uid,cfg.noteId,cfg.authorUid].every(v=>/^[a-f0-9]{24}$/.test(v||'')))
    throw new Error('QUESTION_BACKGROUND_OWNED_BINDING_REQUIRED');
  const pkg=path.resolve(cfg.packageRoot),meta=JSON.parse(fs.readFileSync(path.join(pkg,'package.json')));
  if(meta.name!=='@jackwener/opencli'||meta.version!=='2.0.2')throw new Error('CAPABILITY_MISMATCH');
  const load=p=>import(pathToFileURL(path.join(pkg,'dist/src',p)).href);
  const {requestDaemon}=await load('browser/daemon-transport.js');
  requirePinnedProfile(await connectorStatus(requestDaemon),cfg.contextId,cfg.extensionVersion);
  const {sendCommandFull,sendCommand,setDaemonCommandTimeoutSeconds}=await load('browser/daemon-client.js');
  setDaemonCommandTimeoutSeconds(30);
  // Existing lease only. No connect/create/select/activate or foreground fallback.
  const bound={contextId:cfg.contextId,session:cfg.session,page:cfg.tab,
    surface:'adapter',siteSession:'persistent',windowMode:'background'};
  const tabs=await sendCommandFull('tabs',{...bound,op:'list'});
  const rows=Array.isArray(tabs.data)?tabs.data:tabs.data?.tabs;
  if(!Array.isArray(rows)||rows.filter(t=>t.page===cfg.tab).length!==1)
    throw new Error('QUESTION_EXISTING_LEASE_REQUIRED');
  const target=rows.find(t=>t.page===cfg.tab);
  const native=(method,args)=>sendCommand('chrome-call',{contextId:cfg.contextId,chromeMethod:method,chromeArgs:args});
  const matches=await native('tabs.query',[{url:target.url}]);
  if(matches.length!==1||!Number.isInteger(matches[0].id)||!Number.isInteger(matches[0].windowId))
    throw new Error('QUESTION_NATIVE_TARGET_UNCONFIRMED');
  const beforeTab=matches[0],before=await native('windows.get',[beforeTab.windowId,{populate:false}]);
  if(beforeTab.url!==target.url||typeof beforeTab.active!=='boolean'||before.id!==beforeTab.windowId||
    typeof before.focused!=='boolean'||!['normal','minimized','maximized','fullscreen','locked-fullscreen'].includes(before.state))
    throw new Error('QUESTION_NATIVE_TARGET_UNCONFIRMED');
  const {buildEvaluateExpression}=await load('browser/utils.js');
  const opts={action:cfg.action,noteId:cfg.noteId,uid:cfg.uid,authorUid:cfg.authorUid,
    message:cfg.message,documentTimeOrigin:cfg.documentTimeOrigin,attemptToken:cfg.attemptToken};
  const code=buildEvaluateExpression(`(${questionDom.toString()})(${JSON.stringify(opts)})`,[]);
  const data=(await executeBoundDom(sendCommandFull,{...cfg,windowMode:'background'},code)).data;
  if(data?.error)throw new Error(data.error);
  if(cfg.action!=='probe') {
    const postCode=buildEvaluateExpression(`(${questionDom.toString()})(${JSON.stringify({...opts,action:'probe'})})`,[]);
    const post=(await executeBoundDom(sendCommandFull,{...cfg,windowMode:'background'},postCode)).data;
    if(post?.error)throw new Error(post.error);
    if(post.documentTimeOrigin!==opts.documentTimeOrigin)throw new Error('QUESTION_DOCUMENT_CHANGED');
  }
  const afterTab=await native('tabs.get',[beforeTab.id]);
  const after=await native('windows.get',[beforeTab.windowId,{populate:false}]);
  if(afterTab.windowId!==beforeTab.windowId||afterTab.url!==beforeTab.url||afterTab.active!==beforeTab.active||
    after.focused!==before.focused||after.state!==before.state)throw new Error('QUESTION_WINDOW_STATE_CHANGED');
  return {...data,windowStateUnchanged:true,windowFocusedBefore:before.focused,windowFocusedAfter:after.focused};
}
async function respond(cfg) {
  try{return {ok:true,data:await run(cfg),requestId:cfg.requestId};}
  catch(e){return {ok:false,requestId:cfg.requestId,error:{code:/^[A-Z][A-Z_]+$/.test(e.message)?e.message:'QUESTION_COMMAND_UNKNOWN'}};}
}
if(process.argv[1]&&pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url){
  const {createInterface}=await import('node:readline');
  for await(const line of createInterface({input:process.stdin,crlfDelay:Infinity})){
    let cfg;try{cfg=JSON.parse(line);}catch{console.log(JSON.stringify({ok:false,error:{code:'INVALID_REQUEST'}}));continue;}
    console.log(JSON.stringify(await respond(cfg)));
  }
}
