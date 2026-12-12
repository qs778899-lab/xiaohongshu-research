"""Read candidate links in the current background search without touching pagination."""
import argparse
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import xhs_bridge as bridge
import xhs_project as xp
from xhs_batch import batch_lock
from xhs_concurrency import browser_turn
from xhs_profile_header import archive


def require(ok, code):
    if not ok:
        raise bridge.BridgeError(code)


def check_search(binding, task):
    payload = task['payload']
    query = payload.get('target')
    slot = binding['tabs']['search']
    proof = binding.get('web_validation', {})
    require(binding['state'] == 'ready' and binding.get('background_text_collection') is True
            and not binding.get('foreground_window_roles') and not slot.get('navigation_intent')
            and slot.get('page') and slot.get('session') and slot.get('verified_at')
            and proof.get('uid') == binding['account_uid'] and proof.get('context_id') == binding['context_id']
            and proof.get('snapshot'), 'BACKGROUND_SEARCH_BINDING_REQUIRED')
    fault = payload.get('bridge', {}).get('fault', {})
    require(task['kind'] == 'native' and task['status'] == 'pending' and payload['stage'] == 'search'
            and fault.get('code') == 'BACKGROUND_LAYOUT_UNSETTLED' and fault.get('hold') is True
            and isinstance(query, str) and query.strip(), 'SEARCH_LAYOUT_HOLD_REQUIRED')
    url = slot['last_url']
    bridge.safe_url(url)
    u = urlsplit(url)
    require(u.path.rstrip('/') == '/search_result' and not u.fragment
            and parse_qs(u.query, keep_blank_values=True).get('keyword') == [query],
            'CURRENT_SEARCH_REQUIRED')
    return query, url


def validated_items(data, uid, query, url):
    require(isinstance(data, dict) and data.get('kind') == 'rendered_search_links_v1'
            and data.get('uid') == uid and data.get('query') == query and data.get('url') == url
            and data.get('readOnly') is True and data.get('ordered') is False
            and data.get('complete') is False and isinstance(data.get('items'), list)
            and 0 < len(data['items']) <= 50, 'SEARCH_LINKS_UNCONFIRMED')
    seen = set()
    for row in data['items']:
        require(isinstance(row, dict) and set(row) == {'note_id', 'text', 'url'}
                and isinstance(row['text'], str) and len(row['text']) <= 500
                and isinstance(row['note_id'], str) and re.fullmatch('[a-f0-9]{24}', row['note_id'])
                and row['note_id'] not in seen and isinstance(row['url'], str)
                and not re.search(r'[\ud800-\udfff]', row['url']+row['text']), 'INVALID_SEARCH_LINK')
        href = row['url']
        bridge.safe_url(href)
        u = urlsplit(href)
        params = parse_qs(u.query, keep_blank_values=True)
        tokens = params.get('xsec_token', [])
        require(not u.fragment and len(tokens) == 1 and tokens[0].strip() and 'error_code' not in params
                and bridge.exact_target_observed_urls({'url':href}, 'body', row['note_id']),
                'INVALID_SEARCH_LINK')
        seen.add(row['note_id'])
    return data['items']


def collect(project, name, task_id):
    project = Path(project).resolve()
    xp.legacy.research_path(project)
    with batch_lock(project/'bridge'/'runner'), xp.project_lock(project):
        db = xp.Project(project)
        try:
            task = db.task(task_id)
        finally:
            db.close()
        binding = bridge.load_binding(project, name)
        query, url = check_search(binding, task)
        with browser_turn(project, binding, lambda: bridge.lease(project, binding),
                          time.monotonic()+120, project/'bridge'/'PAUSE') as keys:
            driver = bridge.Driver(binding['runtime'])
            try:
                before = bridge.verify_tab(driver, binding, 'search')
                require(before['url'] == url, 'UNEXPECTED_TARGET_CHANGE')
                data = driver.call('search_links', binding, 'search', stage='search',
                                   expectedPath=urlsplit(url).path, query=query, backgroundText=True)
                after = bridge.verify_tab(driver, binding, 'search')
                require(after['page'] == before['page'] and after['url'] == url, 'UNEXPECTED_TARGET_CHANGE')
                items = validated_items(data, binding['account_uid'], query, url)
            except bridge.BridgeError as exc:
                if exc.code != 'SEARCH_LINKS_NOT_READY':
                    bridge.save_failure(project, name, binding, exc, keys)
                raise
            finally:
                driver.close()
        record = dict(kind='rendered_search_candidates_v1', observed_at=xp.legacy.now(), task_id=task_id,
                      query=query, url=url, uid=binding['account_uid'], items=items, reviewed=False,
                      pagination_advanced=False, sort_confirmed=False, complete=False)
        return {'count':len(items), 'source':archive(project, record), 'pagination_advanced':False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('project', 'binding', 'task'):
        parser.add_argument('--'+field, required=True)
    options = parser.parse_args()
    try:
        print(json.dumps(collect(options.project, options.binding, options.task), ensure_ascii=False))
    except xp.legacy.ResearchError as exc:
        print(json.dumps({'ok':False, 'code':getattr(exc, 'code', 'SEARCH_READ_BLOCKED')}))
        raise SystemExit(1)
