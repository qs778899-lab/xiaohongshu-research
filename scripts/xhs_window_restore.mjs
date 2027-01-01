// Focus only a previously verified, owned research window. No navigation or tab discovery.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {connectorStatus} from './xhs_connector_health.mjs';
import {publicUrl, requirePinnedProfile} from './xhs_bridge_driver.mjs';

export async function focusRegisteredWindow(sendCommand, sendCommandFull, cfg) {
  if (!/^[\w-]{1,128}$/.test(cfg.contextId || '') ||
      !/^xhs-[\w-]{1,100}$/.test(cfg.session || '') ||
      !/^[A-Fa-f0-9]{32}$/.test(cfg.page || '') ||
      !Number.isInteger(cfg.tabId) || cfg.tabId < 0 ||
      !Number.isInteger(cfg.windowId) || cfg.windowId < 0 ||
      cfg.owned !== true) throw new Error('OWNED_WINDOW_TARGET_REQUIRED');
  publicUrl(cfg.url);
  if (cfg.url.includes('*')) throw new Error('EXACT_URL_REQUIRED');
  const call = (method, args) => sendCommand('chrome-call', {
    contextId: cfg.contextId, chromeMethod: method, chromeArgs: args});
  const read = async () => {
    const tab = await call('tabs.get', [cfg.tabId]);
    if (tab?.id !== cfg.tabId || tab.windowId !== cfg.windowId ||
        tab.url !== cfg.url || tab.active !== true)
      throw new Error('OWNED_WINDOW_TARGET_CHANGED');
    const win = await call('windows.get', [cfg.windowId, {populate: false}]);
    if (win?.id !== cfg.windowId || typeof win.focused !== 'boolean' ||
        !['normal', 'minimized', 'maximized', 'fullscreen', 'locked-fullscreen'].includes(win.state))
      throw new Error('OWNED_WINDOW_IDENTITY_UNCONFIRMED');
    return {tab: {id: tab.id, windowId: tab.windowId, url: tab.url, active: true},
      window: {id: win.id, focused: win.focused, state: win.state}};
  };
  const before = await read();
  let submitted = false;
  if (!before.window.focused || before.window.state === 'minimized') {
    submitted = true;
    // Use the owning session's supported foreground route. A raw native
    // windows.update is correctly rejected for protected OpenCLI containers.
    const selected = await sendCommandFull('tabs', {op: 'select', page: cfg.page,
      contextId: cfg.contextId, session: cfg.session, surface: 'adapter',
      siteSession: 'persistent', windowMode: 'foreground'});
    if (selected?.page !== cfg.page) throw new Error('OWNED_WINDOW_SELECTED_TARGET_MISMATCH');
  }
  const after = await read();
  return {before, after, windowFocusSubmitted: submitted,
    windowRestoreSubmitted: submitted && before.window.state === 'minimized',
    windowFocusConfirmed: after.window.focused && after.window.state !== 'minimized',
    navigationSubmitted: false, tabSelectionSubmitted: submitted, pageVisibilityVerified: false};
}

async function main(cfg) {
  const pkg = path.resolve(cfg.packageRoot);
  const meta = JSON.parse(fs.readFileSync(path.join(pkg, 'package.json'), 'utf8'));
  if (meta.name !== '@jackwener/opencli' || meta.version !== '2.0.2')
    throw new Error('CAPABILITY_MISMATCH');
  const load = p => import(pathToFileURL(path.join(pkg, 'dist/src', p)).href);
  const {requestDaemon} = await load('browser/daemon-transport.js');
  requirePinnedProfile(await connectorStatus(requestDaemon), cfg.contextId, cfg.extensionVersion);
  const {daemonLifecycleHooks} = await load('browser/daemon-lifecycle.js');
  daemonLifecycleHooks.requestDaemonShutdown = async () => {throw new Error('DAEMON_CHANGED_RECHECK_REQUIRED');};
  daemonLifecycleHooks.spawnDaemonProcess = () => {throw new Error('CONNECTOR_OFFLINE');};
  const {sendCommand, sendCommandFull, setDaemonCommandTimeoutSeconds} = await load('browser/daemon-client.js');
  setDaemonCommandTimeoutSeconds(30);
  return focusRegisteredWindow(sendCommand, sendCommandFull, cfg);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  try {process.stdout.write(JSON.stringify({ok: true, data: await main(JSON.parse(fs.readFileSync(0, 'utf8')))}));}
  catch (error) {process.stdout.write(JSON.stringify({ok: false, code: error.message})); process.exitCode = 1;}
}
