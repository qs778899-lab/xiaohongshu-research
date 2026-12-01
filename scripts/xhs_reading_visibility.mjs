// The pinned extension focuses a container on owned-lease creation, not tab selection.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {inspectDom,publicUrl,requirePinnedProfile} from './xhs_bridge_driver.mjs';
import {connectorStatus} from './xhs_connector_health.mjs';

export async function revealBoundPage(sendCommandFull,cfg) {
  if(cfg.owned!==true || cfg.windowMode!=='foreground' ||
     !/^[A-Fa-f0-9]{32}$/.test(cfg.page||'') || !/^[a-f0-9]{24}$/.test(cfg.uid||'') ||
     !/^[\w-]{1,128}$/.test(cfg.contextId||'') || !/^xhs-[\w-]{1,100}$/.test(cfg.session||'') ||
     !/^xhs-focus-[a-f0-9]{40}$/.test(cfg.helperSession||''))
    throw new Error('OWNED_FOREGROUND_AUTHORIZATION_REQUIRED');
  publicUrl(cfg.url);
  const bound={page:cfg.page,contextId:cfg.contextId,session:cfg.session,
    surface:'adapter',siteSession:'persistent',windowMode:'foreground'};
  const guard=async()=>{
    const r=await sendCommandFull('exec',{...bound,code:`(()=>{const c=(${inspectDom.toString()})(${JSON.stringify({uid:cfg.uid,guardOnly:true})});return c;})()`});
    if(r?.page!==cfg.page)throw new Error('READING_TARGET_UNCONFIRMED');
    if(r.data?.error)throw new Error(r.data.error);
    if(r.data?.uid!==cfg.uid)throw new Error('ACCOUNT_MISMATCH');
    if(r.data?.url!==cfg.url)throw new Error('UNEXPECTED_TARGET_CHANGE');
    return r.data;
  };
  const before=await guard();
  const helper={...bound,session:cfg.helperSession};delete helper.page;
  const existing=await sendCommandFull('tabs',{...helper,op:'list'});
  if(!Array.isArray(existing.data)||existing.data.length!==0)throw new Error('READING_HELPER_ALREADY_EXISTS');
  let helperPage=null;let cleanupSubmitted=false;
  const cleanup=async()=>{
    if(!helperPage||cleanupSubmitted)return;
    cleanupSubmitted=true;
    const closed=await sendCommandFull('tabs',{...helper,page:helperPage,op:'close'});
    if(closed.data?.closed!==helperPage)throw new Error('READING_HELPER_CLEANUP_UNCONFIRMED');
  };
  try {
    // No URL means a blank owned tab. The original website is never navigated.
    const created=await sendCommandFull('tabs',{...helper,op:'new'});
    if(!/^[A-Fa-f0-9]{32}$/.test(created.page||'')||created.page===cfg.page)
      throw new Error('READING_HELPER_CREATE_OUTCOME_UNKNOWN');
    helperPage=created.page;
    const selected=await sendCommandFull('tabs',{...bound,op:'select'});
    if(selected.page!==cfg.page)throw new Error('READING_SELECTION_UNCONFIRMED');
    const after=await guard();
    await cleanup();
    return {revealed:cfg.page,uid:after.uid,url:after.url,visibleBefore:before.visible,
      visibleAfter:after.visible,windowFocusRequested:true,navigationSubmitted:false,
      helperSession:cfg.helperSession,helperPage,helperClosed:true,
      command:'supported_owned_foreground_lease',semanticReviewed:false};
  } catch(error) {
    if(helperPage&&!cleanupSubmitted) {
      try{await cleanup();}catch(cleanupError){error.cleanupCode=cleanupError.message;}
    }
    error.helperPage=helperPage;error.helperSession=cfg.helperSession;throw error;
  }
}

async function main(cfg) {
  const pkg=path.resolve(cfg.packageRoot);const meta=JSON.parse(fs.readFileSync(path.join(pkg,'package.json'),'utf8'));
  if(meta.name!=='@jackwener/opencli'||meta.version!=='2.0.2')throw new Error('CAPABILITY_MISMATCH');
  const load=p=>import(pathToFileURL(path.join(pkg,'dist/src',p)).href);
  const {requestDaemon}=await load('browser/daemon-transport.js');
  requirePinnedProfile(await connectorStatus(requestDaemon),cfg.contextId,cfg.extensionVersion);
  const {daemonLifecycleHooks}=await load('browser/daemon-lifecycle.js');
  daemonLifecycleHooks.requestDaemonShutdown=async()=>{throw new Error('DAEMON_CHANGED_RECHECK_REQUIRED');};
  daemonLifecycleHooks.spawnDaemonProcess=()=>{throw new Error('CONNECTOR_OFFLINE');};
  const {sendCommandFull,setDaemonCommandTimeoutSeconds}=await load('browser/daemon-client.js');
  setDaemonCommandTimeoutSeconds(30);return revealBoundPage(sendCommandFull,cfg);
}
if(process.argv[1]&&fileURLToPath(import.meta.url)===path.resolve(process.argv[1])) {
  try{process.stdout.write(JSON.stringify({ok:true,data:await main(JSON.parse(fs.readFileSync(0,'utf8')))}));}
  catch(e){process.stdout.write(JSON.stringify({ok:false,code:/^[A-Z][A-Z0-9_]+$/.test(e.message)?e.message:'READING_REVEAL_OUTCOME_UNKNOWN',cleanupCode:e.cleanupCode||null,helperPage:e.helperPage||null,helperSession:e.helperSession||null}));process.exitCode=1;}
}
