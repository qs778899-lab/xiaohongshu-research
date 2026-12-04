// Select one observed public research tab without focusing its window.
import fs from 'node:fs';
import path from 'node:path';
import {pathToFileURL} from 'node:url';
import {connectorStatus} from './xhs_connector_health.mjs';
import {requirePinnedProfile} from './xhs_bridge_driver.mjs';

export function validateTarget(target) {
  if (!Number.isInteger(target?.tabId) || !Number.isInteger(target?.windowId))
    throw new Error('OBSERVED_TAB_IDS_REQUIRED');
  const u = new URL(target.url);
  if (u.origin !== 'https://www.xiaohongshu.com' || u.username || u.password || u.port ||
      u.searchParams.has('error_code') || u.searchParams.get('source') === '404' ||
      !/^\/(?:explore|search_result)(?:\/[a-f0-9]{24})?\/?$|^\/search_result_ai\/?$|^\/user\/profile\/[a-f0-9]{24}(?:\/[a-f0-9]{24})?\/?$/.test(u.pathname))
    throw new Error('PUBLIC_RESEARCH_TAB_REQUIRED');
  return target;
}

export async function selectObservedTab(sendCommand, contextId, target) {
  validateTarget(target);
  if (!/^[\w-]{1,128}$/.test(contextId || '')) throw new Error('EXPLICIT_BINDING_REQUIRED');
  const call = (method, args) => sendCommand('chrome-call', {
    contextId, surface: 'browser', chromeMethod: method, chromeArgs: args,
  });
  const same = t => t?.id === target.tabId && t.windowId === target.windowId && t.url === target.url;
  const before = await call('tabs.get', [target.tabId]);
  if (!same(before) || typeof before.active !== 'boolean') throw new Error('OBSERVED_TAB_CHANGED');
  if (!before.active) await call('tabs.update', [target.tabId, {active: true}]);
  const after = await call('tabs.get', [target.tabId]);
  if (!same(after) || after.active !== true) throw new Error('TAB_SELECTION_UNCONFIRMED');
  return {
    scope: 'source_bound_xhs_tab_selection_only',
    target: {tabId: after.id, windowId: after.windowId, url: after.url, active: true},
    tabSelectionSubmitted: !before.active, windowFocusRequested: false,
    navigationSubmitted: false, tabCreationSubmitted: false, tabCloseSubmitted: false,
    pageContentRead: false, collectionPermitted: false, verificationCompleted: false,
  };
}

export async function main(cfg, commandOverride) {
  const pkg = path.resolve(cfg.packageRoot);
  const meta = JSON.parse(fs.readFileSync(path.join(pkg, 'package.json'), 'utf8'));
  if (meta.name !== '@jackwener/opencli' || meta.version !== '2.0.2') throw new Error('CAPABILITY_MISMATCH');
  const load = p => import(pathToFileURL(path.join(pkg, 'dist/src', p)).href);
  const {requestDaemon} = await load('browser/daemon-transport.js');
  requirePinnedProfile(await connectorStatus(requestDaemon), cfg.contextId, cfg.extensionVersion);
  const {sendCommand} = await load('browser/daemon-client.js');
  return selectObservedTab(commandOverride || sendCommand, cfg.contextId, cfg.target);
}

if (process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url) {
  try { console.log(JSON.stringify({ok: true, data: await main(JSON.parse(fs.readFileSync(0, 'utf8')))})); }
  catch (e) {
    const code = typeof e.code === 'string' ? e.code.toUpperCase() : '';
    console.log(JSON.stringify({ok: false, error: /^[A-Z][A-Z0-9_]+$/.test(code) ? code
      : /^[A-Z][A-Z0-9_]+$/.test(e.message) ? e.message : 'TAB_SELECTION_FAILED'}));
    process.exitCode = 1;
  }
}
