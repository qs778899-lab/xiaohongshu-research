import assert from 'node:assert/strict';
import test from 'node:test';
import {selectObservedTab, validateTarget} from './xhs_select_observed_tab.mjs';

const target = {tabId: 71, windowId: 8, url: 'https://www.xiaohongshu.com/search_result_ai?keyword=sample'};
function transport(before = {}, after = {}) {
  const calls = [];
  const row = {id: 71, windowId: 8, url: target.url, active: false, ...before};
  let gets = 0;
  return {calls, send: async (name, args) => {
    calls.push([name, args]);
    if (args.chromeMethod === 'tabs.get') return ++gets === 1 ? {...row} : {...row, active: true, ...after};
    if (args.chromeMethod === 'tabs.update') return {...row, active: true};
    throw new Error('UNEXPECTED_MUTATION');
  }};
}
test('selects only the exact observed tab; never focuses or navigates a window', async () => {
  const t = transport(); const r = await selectObservedTab(t.send, 'demo-profile', target);
  assert.deepEqual(t.calls.map(x => x[1].chromeMethod), ['tabs.get', 'tabs.update', 'tabs.get']);
  assert.deepEqual(t.calls[1][1].chromeArgs, [71, {active: true}]);
  assert.ok(t.calls.every(x => x[1].contextId === 'demo-profile'));
  assert.ok(t.calls.every(x => x[1].surface === 'browser'));
  assert.equal(r.windowFocusRequested, false); assert.equal(r.collectionPermitted, false);
  assert.equal(r.verificationCompleted, false);
});
test('already-selected tab causes no mutation', async () => {
  const t = transport({active: true}); const r = await selectObservedTab(t.send, 'demo-profile', target);
  assert.equal(r.tabSelectionSubmitted, false);
  assert.deepEqual(t.calls.map(x => x[1].chromeMethod), ['tabs.get', 'tabs.get']);
});
for (const changed of [{id: 72}, {windowId: 9}, {url: 'https://www.xiaohongshu.com/explore'}]) {
  test('rejects a changed source before selecting: ' + JSON.stringify(changed), async () => {
    const t = transport(changed);
    await assert.rejects(selectObservedTab(t.send, 'demo-profile', target), /OBSERVED_TAB_CHANGED/);
    assert.equal(t.calls.length, 1);
  });
}
test('unconfirmed selection is not retried', async () => {
  const t = transport({}, {active: false});
  await assert.rejects(selectObservedTab(t.send, 'demo-profile', target), /TAB_SELECTION_UNCONFIRMED/);
  assert.equal(t.calls.filter(x => x[1].chromeMethod === 'tabs.update').length, 1);
});
test('managed sessions are respected without a fallback mutation', async () => {
  const t = transport();
  const send = async (action, args) => {
    if (args.chromeMethod === 'tabs.update') {
      t.calls.push([action, args]);
      const error = new Error('Managed resource conflict'); error.code = 'managed_resource_conflict'; throw error;
    }
    return t.send(action, args);
  };
  await assert.rejects(selectObservedTab(send, 'demo-profile', target), e => e.code === 'managed_resource_conflict');
  assert.deepEqual(t.calls.map(x => x[1].chromeMethod), ['tabs.get', 'tabs.update']);
});
for (const url of ['https://example.test/explore', 'https://www.xiaohongshu.com/website-login/captcha',
                   'https://www.xiaohongshu.com/explore?source=404', 'https://www.xiaohongshu.com/explore?error_code=1']) {
  test('refuses nonpublic or restricted target: ' + url, () => {
    assert.throws(() => validateTarget({...target, url}), /PUBLIC_RESEARCH_TAB_REQUIRED/);
  });
}
