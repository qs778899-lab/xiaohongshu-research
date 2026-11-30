"""Optional single-round-trip body capture, adapted from the Gemini collector."""
from urllib.parse import urlparse
import xhs_bridge as bridge
import xhs_research as legacy


def capture_current_body(project, binding, driver, task):
    payload = task['payload']
    if payload['stage'] != 'body' or not bridge.background_text_allowed(binding, 'body'):
        return None
    if payload['target'] in binding.get('manual_excluded_note_ids', []):
        raise bridge.BridgeError('ORIGINAL_NOTE_ACCESS_UNRESOLVED')
    slot = binding.get('tabs', {}).get('detail', {})
    if not slot.get('page') or slot.get('navigation_intent') or not slot.get('last_url'):
        return None
    url = bridge.observed_url(project.path, task)
    expected = urlparse(url).path
    if bridge.target_path(urlparse(slot['last_url']).path) != bridge.target_path(expected):
        return None
    args = {'stage': 'body', 'expectedPath': expected, 'backgroundText': True}
    try:
        data = driver.call('verified_capture', binding, 'detail', **args)
    except bridge.BridgeError as exc:
        if exc.code in {'TARGET_MISMATCH', 'CONTENT_LOADING', 'TARGET_MISSING', 'ACTION_NOT_ALLOWED'}:
            return None
        raise
    if not isinstance(data, dict) or data.get('page') != slot['page']:
        raise bridge.BridgeError('TARGET_MISMATCH')
    bridge.safe_url(data.get('url', ''))
    if data.get('uid') != binding['account_uid']:
        raise bridge.BridgeError('ACCOUNT_MISMATCH')
    if not isinstance(data.get('visible'), bool):
        raise bridge.BridgeError('TARGET_VISIBILITY_UNCONFIRMED')
    if bridge.target_path(urlparse(data['url']).path) != bridge.target_path(expected):
        raise bridge.BridgeError('UNEXPECTED_TARGET_CHANGE')
    if data.get('windowId') is not None:
        if binding.get('manual_single_tab') and slot.get('window_id') is not None and slot['window_id'] != data['windowId']:
            raise bridge.BridgeError('TARGET_MISMATCH')
        slot['window_id'] = data['windowId']
    slot.update(last_url=data['url'], verified_at=legacy.now())
    return url, 'detail', args, data
