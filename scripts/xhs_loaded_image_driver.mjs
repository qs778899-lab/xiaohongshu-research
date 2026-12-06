import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {connectorStatus} from './xhs_connector_health.mjs';
import {inspectDom,selectResults,requirePinnedProfile,executeBoundDom} from './xhs_bridge_driver.mjs';
import {loadedImageDom,backgroundImageLoadingDom} from './xhs_loaded_image_dom.mjs';

export async function observeNativeImageWindow(native,url) {
  const matches=await native('tabs.query',[{url}]);
  if(!Array.isArray(matches)||!matches.length)throw Error('LOADED_IMAGE_NATIVE_TARGET_UNCONFIRMED');
  const tabs=matches.map(t=>({id:t?.id,windowId:t?.windowId,url:t?.url,active:t?.active}));
  const windowId=tabs[0].windowId;
  if(tabs.some(t=>!Number.isInteger(t.id)||t.id<0||!Number.isInteger(t.windowId)||t.windowId<0||
      t.windowId!==windowId||t.url!==url||typeof t.active!=='boolean')||
      new Set(tabs.map(t=>t.id)).size!==tabs.length)throw Error('LOADED_IMAGE_NATIVE_TARGET_UNCONFIRMED');
  const window=await native('windows.get',[windowId,{populate:false}]);
  if(window?.id!==windowId||typeof window.focused!=='boolean'||typeof window.state!=='string')
    throw Error('LOADED_IMAGE_NATIVE_TARGET_UNCONFIRMED');
  return {tabs,window:{id:window.id,focused:window.focused,state:window.state}};
}

export async function verifyNativeImageWindow(native,url,before) {
  const matches=await native('tabs.query',[{url}]);
  if(!Array.isArray(matches)||matches.length!==before.tabs.length||
      new Set(matches.map(t=>t?.id)).size!==before.tabs.length||
      matches.some(t=>!before.tabs.some(b=>b.id===t?.id&&b.windowId===t.windowId&&b.url===t.url&&b.active===t.active)))
    throw Error('LOADED_IMAGE_WINDOW_CHANGED');
  for(const tab of before.tabs) {
    const after=await native('tabs.get',[tab.id]);
    if(after?.id!==tab.id||after.windowId!==tab.windowId||after.url!==tab.url||after.active!==tab.active)
      throw Error('LOADED_IMAGE_WINDOW_CHANGED');
  }
  const after=await native('windows.get',[before.window.id,{populate:false}]);
  if(after?.id!==before.window.id||after.focused!==before.window.focused||after.state!==before.window.state)
    throw Error('LOADED_IMAGE_WINDOW_CHANGED');
  return {windowStateUnchanged:true,windowFocusedBefore:before.window.focused,windowFocusedAfter:after.focused,
    nativeUrlMatchCount:before.tabs.length,nativeWindowScope:'same_window_matching_tabs_unchanged'};
}

export async function run(c) {
  if(!['read','prepare','restore'].includes(c.action)||c.windowMode&&c.windowMode!=='background'||c.surface||
    !/^[A-Fa-f0-9]{32}$/.test(c.tab||''))throw Error('LOADED_IMAGE_BACKGROUND_TARGET_REQUIRED');
  const root=path.resolve(c.packageRoot),meta=JSON.parse(fs.readFileSync(path.join(root,'package.json')));
  if(meta.name!=='@jackwener/opencli'||meta.version!=='2.0.2')throw Error('CAPABILITY_MISMATCH');
  const load=p=>import(pathToFileURL(path.join(root,'dist/src',p)).href);
  const {requestDaemon}=await load('browser/daemon-transport.js');
  requirePinnedProfile(await connectorStatus(requestDaemon),c.contextId,c.extensionVersion);
  const {sendCommand,sendCommandFull,setDaemonCommandTimeoutSeconds}=await load('browser/daemon-client.js');
  setDaemonCommandTimeoutSeconds(30);
  const bound={contextId:c.contextId,session:c.session,page:c.tab,surface:'adapter',siteSession:'persistent',windowMode:'background'};
  const tabs=await sendCommand('tabs',{...bound,op:'list'}),matches=tabs.filter(t=>t.page===c.tab);
  if(matches.length!==1)throw Error('LOADED_IMAGE_EXISTING_LEASE_REQUIRED');
  const target=matches[0],native=(method,args)=>sendCommand('chrome-call',{contextId:c.contextId,chromeMethod:method,chromeArgs:args});
  // The CDP lease selects the read target. Same-URL tabs are only a read-only
  // window audit; never infer the leased page from whichever tab is active.
  const before=await observeNativeImageWindow(native,target.url);
  const o={uid:c.uid,noteId:c.noteId,kind:c.kind,commentId:c.commentId,imageUrl:c.imageUrl,inspectOnly:c.inspectOnly,
    action:c.action,index:c.index,count:c.count,documentTimeOrigin:c.documentTimeOrigin,inventoryUrl:c.inventoryUrl,token:c.token,
    stage:'body',backgroundText:true,expectedPath:'/explore/'+c.noteId,guardOnly:true};
  const guard=`(${inspectDom.toString()})`;
  const dom=(c.action==='read'?loadedImageDom:backgroundImageLoadingDom).toString().replaceAll('GUARD(o)',`${guard}(o)`);
  const {buildEvaluateExpression}=await load('browser/utils.js');
  const code=buildEvaluateExpression(`(()=>{const selectResults=${selectResults.toString()};return (${dom})(${JSON.stringify(o)});})()`,[]);
  const data=(await executeBoundDom(sendCommandFull,{...c,windowMode:'background'},code)).data;
  if(data?.error)throw Error(data.error);
  const proof=await verifyNativeImageWindow(native,target.url,before);
  return {...data,...proof};
}
if(process.argv[1]&&pathToFileURL(path.resolve(process.argv[1])).href===import.meta.url){
  const {createInterface}=await import('node:readline');
  for await(const line of createInterface({input:process.stdin,crlfDelay:Infinity})){
    let c;try{c=JSON.parse(line);console.log(JSON.stringify({ok:true,data:await run(c),requestId:c.requestId}));}
    catch(e){console.log(JSON.stringify({ok:false,requestId:c?.requestId,error:{code:/^[A-Z][A-Z_]+$/.test(e.message)?e.message:'LOADED_IMAGE_COMMAND_UNKNOWN'}}));}
  }
}
