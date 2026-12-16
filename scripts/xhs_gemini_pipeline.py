#!/usr/bin/env python3
"""Dual-mode Gemini async collect + parallel review pipeline for xiaohongshu-research.

Preserves single-account serial browser locking, immutable SHA-256 snapshots,
and fail-closed STOP guardrails while running Gemini review/triage/vision
asynchronously in parallel with collection.
"""
from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import sys
import threading
import time
import uuid

import xhs_account_identity as identity
import xhs_bridge as bridge
import xhs_gemini_client as gc
import xhs_native as native
import xhs_project as xp
import xhs_research as legacy
import xhs_rounds as rounds

DEFAULT_DEEP_OPTIONS = {'deepRoots': 50, 'deepReplyClicks': 5, 'deepBudgetMs': 14000}
STAGE_REVIEW_ORDER = {'body': 0, 'roots': 1, 'replies': 2, 'search': 3, 'author': 4, 'images': 5}
STAGE_COLLECT_ORDER = {'body': 0, 'roots': 1, 'replies': 2, 'author': 3, 'search': 4, 'images': 5, 'video': 6}
HEX_24_RE = re.compile(r'^[a-f0-9]{24}$')


def _gemini_dir(project: Path) -> Path:
    root = Path(project).resolve() / 'gemini'
    if root.is_symlink():
        raise legacy.ResearchError('Project gemini directory must not be a symlink')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def _append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise legacy.ResearchError('Journal path must not be a symlink')
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def enable_wal(project: Path) -> None:
    """Enable SQLite WAL mode for smooth concurrent reader/short-writer access."""
    database = Path(project).resolve() / 'project.sqlite3'
    if not database.is_file() or database.is_symlink():
        return
    conn = sqlite3.connect(database, timeout=15)
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA busy_timeout=15000')
        conn.commit()
    finally:
        conn.close()


def _open_project(project: Path) -> xp.Project:
    db = xp.Project(project)
    db.db.execute('PRAGMA busy_timeout=15000')
    rounds.schema(db)
    return db


def _extract_cards_from_packet(packet: dict) -> list[dict]:
    cards = []
    seen = set()
    for snap in packet.get('snapshots') or []:
        h = snap.get('hash', '')
        raw_path = Path(snap.get('file', ''))
        if not raw_path.is_file():
            continue
        raw = json.loads(raw_path.read_text(encoding='utf-8'))
        raw_cards = raw.get('cards') or []
        reading_cards = (snap.get('reading') or {}).get('cards')
        target_urls = {c.get('url') for c in reading_cards if isinstance(c, dict)} if isinstance(reading_cards, list) else None
        for idx, card in enumerate(raw_cards):
            if not isinstance(card, dict):
                continue
            url = card.get('url') or ''
            if target_urls is not None and url not in target_urls:
                continue
            key = rounds.card_review_key(card)
            if not key:
                continue
            nid = key[0]
            locator = f'cards/{idx}'
            dedupe_key = (nid, locator)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            raw_title = (card.get('title') or '').strip()
            raw_text = card.get('text') or ''
            if not raw_title and raw_text:
                first_line = next((ln.strip() for ln in str(raw_text).splitlines() if ln.strip()), '')
                raw_title = first_line[:120]
            cards.append({
                'note_id': nid,
                'locator': locator,
                'sha256': h,
                'url': url,
                'source_file': str(raw_path),
                'text': raw_text,
                'title': raw_title,
                'author': card.get('author') or '',
            })
    return cards


def _read_unreviewed_media_items(db: xp.Project, task: dict) -> list[dict]:
    note_id = task['payload']['target']
    rows = db.db.execute(
        "SELECT media_key, kind, body, state FROM media_inventory WHERE note_id=? AND state='captured_unreviewed' ORDER BY media_key",
        (note_id,),
    ).fetchall()
    out = []
    for row in rows:
        key = str(row['media_key'])
        kind = row['kind']
        is_body = kind == 'image' and key.startswith('body:')
        is_comment = kind == 'comment_image' and key.startswith('comment:')
        if not (is_body or is_comment):
            continue
        body = json.loads(row['body'])
        file_path = body.get('file', '')
        sha = body.get('sha256', '')
        pos = body.get('position') if isinstance(body.get('position'), int) else body.get('image_index')
        if file_path and sha and isinstance(pos, int) and Path(file_path).is_file():
            item = {
                'media_key': key,
                'kind': kind,
                'note_id': note_id,
                'position': pos,
                'file': file_path,
                'sha256': sha,
                'url': body.get('url', '') or body.get('source_asset_url', ''),
            }
            if is_comment:
                item['comment_id'] = body.get('comment_id', '')
                item['comment_context'] = body.get('comment_context') or {}
            out.append(item)
    return out


def find_reviewable_tasks(db: xp.Project, *, round_id: str | None = None,
                          include_media: bool = False, skip_ids: set[str] | None = None,
                          task_ids: set[str] | list[str] | None = None,
                          stages: set[str] | None = None) -> list[dict]:
    skip = skip_ids or set()
    selected = set(task_ids) if task_ids is not None else None
    allowed = set(rounds.task_ids(db, round_id)) if round_id else None
    dispatch = native.dispatch_snapshot(db)
    candidates = []
    for row in db.db.execute("SELECT id FROM tasks WHERE kind='native' AND status='pending' ORDER BY priority, turn, id"):
        tid = row['id']
        if tid in skip or (allowed is not None and tid not in allowed):
            continue
        if selected is not None and tid not in selected:
            continue
        task = db.task(tid, native_dispatch=dispatch)
        p = task['payload']
        stage = p.get('stage')
        if stage not in STAGE_REVIEW_ORDER:
            continue
        if stages is not None and stage not in stages:
            continue
        if stage == 'images' and not include_media:
            continue
        pr = p.get('bridge') or {}
        known = list(dict.fromkeys(pr.get('hashes') or []))
        if not known:
            continue
        reviewed = set(pr.get('reviewed_hashes') or [])
        diagnosed = set(bridge.capture_diagnostic_status(db, task)['confirmed_hashes']) if stage == 'images' else set()
        unread_hashes = [h for h in known if h not in reviewed and h not in diagnosed]
        has_unread_media = stage == 'images' and bool(_read_unreviewed_media_items(db, task))
        if not unread_hashes and not has_unread_media:
            continue
        candidates.append(task)
    candidates.sort(key=lambda t: (STAGE_REVIEW_ORDER.get(t['payload'].get('stage'), 99), t.get('priority', 50), t['id']))
    return candidates


def _update_discoveries(project: Path, *, task_id: str, stage: str, source_hashes: list[str],
                        aliases: list[str], queries: list[str], authors: list[str]) -> None:
    if not (aliases or queries or authors):
        return
    path = _gemini_dir(project) / 'discoveries.json'
    data = legacy.read_json(path, {'format': 'xhs-gemini-discoveries-v1', 'aliases': {}, 'queries': {}, 'authors': {}})
    for bucket, values in (('aliases', aliases), ('queries', queries), ('authors', authors)):
        store = data.setdefault(bucket, {})
        for value in values:
            entry = store.setdefault(value, {'count': 0, 'sources': [], 'first_seen': legacy.now()})
            entry['count'] += 1
            entry['last_seen'] = legacy.now()
            ref = {'task_id': task_id, 'stage': stage, 'hashes': source_hashes[:4]}
            if ref not in entry['sources']:
                entry['sources'].append(ref)
    legacy.write_json(path, data)


def auto_attach_observed_sources(project: Path, *, task_ids: list[str] | None = None) -> dict:
    """Attach or upgrade observed URLs from already-captured raw snapshots for pending non-search tasks."""
    project = Path(project).resolve()
    raw_dir = project / 'bridge' / 'raw'
    if not raw_dir.is_dir() or raw_dir.is_symlink():
        return {'attached': 0, 'upgraded': 0, 'items': []}
    selected = set(task_ids) if task_ids is not None else None
    needing: list[tuple[str, str, str, tuple[int, int, int]]] = []
    with xp.project_lock(project):
        db = _open_project(project)
        try:
            dispatch = native.dispatch_snapshot(db)
            for row in db.db.execute("SELECT id FROM tasks WHERE kind='native' AND status='pending' ORDER BY priority, id"):
                tid = row['id']
                if selected is not None and tid not in selected:
                    continue
                task = db.task(tid, native_dispatch=dispatch)
                p = task['payload']
                stage = p.get('stage')
                target = p.get('target') or ''
                if stage not in (bridge.STAGES - {'search'}) or not HEX_24_RE.fullmatch(target):
                    continue
                fault = (p.get('bridge') or {}).get('fault') or {}
                if fault.get('hold') and fault.get('code') != 'OBSERVED_SOURCE_URL_REQUIRED':
                    continue
                current_rank = (-1, -1, -1)
                if fault.get('code') != 'OBSERVED_SOURCE_URL_REQUIRED':
                    try:
                        cur_url = bridge.observed_url(project, task)
                        current_rank = bridge.observed_url_rank(cur_url, stage, target)
                    except bridge.BridgeError:
                        current_rank = (-1, -1, -1)
                if current_rank >= (1, 2, 1):
                    continue
                needing.append((tid, stage, target, current_rank))
        finally:
            db.close()
    if not needing:
        return {'attached': 0, 'upgraded': 0, 'items': []}
    raw_files = sorted(
        (fp for fp in raw_dir.iterdir() if fp.is_file() and not fp.is_symlink() and fp.suffix == '.json'),
        key=lambda fp: fp.stat().st_mtime,
        reverse=True,
    )
    wanted_targets = {target for _, _, target, _ in needing}
    # Index candidate raw files mentioning any wanted target ID (canonical signed URL preferred).
    best_source: dict[tuple[str, str], tuple[tuple[int, int, int], Path]] = {}
    for fp in raw_files:
        try:
            text = fp.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            continue
        matched_targets = [tgt for tgt in wanted_targets if tgt in text]
        if not matched_targets:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        for tid, stage, target, _ in needing:
            if target not in matched_targets:
                continue
            key = (stage, target)
            if key in best_source and best_source[key][0] >= (1, 2, 1):
                continue
            obs = bridge.exact_target_observed_urls(data, stage, target)
            if not obs:
                continue
            score = max(bridge.observed_url_rank(o.get('normalized_url', ''), stage, target) for o in obs)
            if key not in best_source or score > best_source[key][0]:
                best_source[key] = (score, fp)
    attached: list[dict] = []
    for tid, stage, target, current_rank in needing:
        hit = best_source.get((stage, target))
        if not hit or hit[0] <= current_rank:
            continue
        try:
            res = bridge.attach_source(project, tid, str(hit[1]))
            attached.append({'task_id': tid, 'stage': stage, 'target': target,
                             'source_file': str(hit[1]), 'url': res.get('url', ''),
                             'upgraded': current_rank != (-1, -1, -1),
                             'source_fault_resolved': res.get('source_fault_resolved', False)})
        except Exception:
            continue
    return {'attached': len(attached), 'upgraded': sum(1 for i in attached if i['upgraded']), 'items': attached}


def _enqueue_downstream(db: xp.Project, project: Path, *, stage: str, task: dict,
                        triage_cards: list[dict] | None = None, triage_result: dict | None = None,
                        body_result: dict | None = None, discovered_queries: list[str] | None = None,
                        round_id: str | None = None, auto_enqueue: bool = True,
                        auto_expand_queries: bool = False, expand_budget: list[int] | None = None) -> list[str]:
    if not auto_enqueue:
        return []
    units = []
    if stage in {'search', 'author'} and triage_result and triage_cards:
        by_key = {(c['note_id'], c['locator']): c for c in triage_cards}
        for dec in triage_result.get('decisions') or []:
            if dec.get('decision') != 'include':
                continue
            card = by_key.get((dec['note_id'], dec['locator']))
            if not card or not card.get('source_file'):
                continue
            units.append({
                'stage': 'body',
                'target': dec['note_id'],
                'priority': int(dec.get('priority', 30)),
                'sources': [card['source_file']],
                'next': f'Gemini triaged include ({dec["reason"][:120]}); collect full note body.',
            })
    elif stage == 'body' and body_result:
        hashes = (task['payload'].get('bridge') or {}).get('hashes') or []
        src = str(project / 'bridge' / 'raw' / (hashes[-1] + '.json')) if hashes else ''
        if src and Path(src).is_file():
            if body_result.get('relevant') or body_result.get('should_collect_comments'):
                target = task['payload']['target']
                units.append({'stage': 'roots', 'target': target, 'priority': 20, 'sources': [src],
                              'next': 'Gemini body review marked relevant/comment-worthy; collect root comments.'})
                units.append({'stage': 'replies', 'target': target, 'priority': 25, 'sources': [src],
                              'next': 'Collect nested replies after root comments.'})
            if body_result.get('relevant') and body_result.get('discovered_authors'):
                try:
                    raw_data = json.loads(Path(src).read_text(encoding='utf-8'))
                except (OSError, ValueError, UnicodeError):
                    raw_data = None
                if isinstance(raw_data, dict):
                    seen_uids: set[str] = set()
                    for uid in body_result.get('discovered_authors') or []:
                        if not isinstance(uid, str) or not HEX_24_RE.fullmatch(uid) or uid in seen_uids:
                            continue
                        seen_uids.add(uid)
                        if bridge.exact_target_observed_urls(raw_data, 'author', uid):
                            units.append({'stage': 'author', 'target': uid, 'priority': 35, 'sources': [src],
                                          'next': 'Gemini body review discovered relevant author with observed profile URL.'})
    if auto_expand_queries and round_id is None and discovered_queries and expand_budget is not None and expand_budget[0] > 0:
        hashes = (task['payload'].get('bridge') or {}).get('hashes') or []
        src = str(project / 'bridge' / 'raw' / (hashes[-1] + '.json')) if hashes else ''
        if src and Path(src).is_file():
            for q in discovered_queries:
                if expand_budget[0] <= 0:
                    break
                q_clean = gc.normalize_ws(q)
                if not q_clean or len(q_clean) > 80:
                    continue
                for sort in xp.SORTS:
                    units.append({'stage': 'search', 'target': q_clean, 'sort': sort, 'priority': 45,
                                  'sources': [src], 'next': 'Gemini dynamic query expansion from grounded evidence.'})
                expand_budget[0] -= 1
    if not units:
        return []
    manifest_dir = _gemini_dir(project) / 'manifests'
    manifest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    manifest_path = manifest_dir / f'{task["id"]}-{uuid.uuid4().hex[:12]}.json'
    legacy.write_json(manifest_path, {'units': units})
    imported = native.import_manifest(db, manifest_path)['task_ids']
    if round_id and imported:
        rounds.inherit_tasks(db, task['id'], imported)
    return imported


def _build_receipt(db: xp.Project, project: Path, task: dict, packet: dict, *,
                   summary: str, model: str, gaps: list[str], positions: list[str],
                   extra: dict | None = None, media_reviewed_keys: list[str] | None = None) -> dict:
    p = task['payload']
    stage = p['stage']
    pr = p.get('bridge') or {}
    unread_hashes = [s['hash'] for s in (packet.get('snapshots') or [])]
    more_entities = bool(packet.get('more_entities'))
    snapshot_hashes = [] if more_entities else unread_hashes
    source_file = (packet['snapshots'][-1]['file'] if packet.get('snapshots')
                   else str(project / 'bridge' / 'raw' / ((pr.get('hashes') or [''])[0] + '.json')))
    url = pr.get('last_url') or ''
    if not url and packet.get('snapshots'):
        snap_data = json.loads(Path(packet['snapshots'][-1]['file']).read_text(encoding='utf-8'))
        url = snap_data.get('url') or ''
    if not url:
        url = bridge.observed_url(project, task)

    complete = False
    end_token = None
    if not more_entities and not gaps and not (pr.get('fault') or {}).get('hold'):
        if stage == 'body' and snapshot_hashes:
            complete = True
            end_token = 'body_text_read'
        elif stage in {'search', 'author'} and pr.get('collection_end') is True:
            complete = True
            end_token = 'platform_end'
        elif stage in {'roots', 'replies'}:
            cs = bridge.reviewed_comment_state(db, task)
            if cs and cs.get('complete') is True:
                complete = True
                end_token = 'platform_end' if stage == 'roots' else 'all_discovered_threads_read'

    receipt = {
        'task_id': task['id'],
        'target': p['target'],
        'action': native.DEFAULT_ACTION.get(stage, 'read'),
        'outcome': 'ready',
        'observed_at': legacy.now(),
        'summary': summary,
        'source_file': source_file,
        'url': url,
        'target_verified': True,
        'content_ready': True,
        'view_consistent': True,
        'content_observed': True,
        'reviewed': True,
        'reviewer': 'gemini',
        'model': model,
        'prompt_version': gc.PROMPT_VERSION,
        'review_packet_id': packet['id'],
        'bridge_snapshot_hashes': snapshot_hashes,
        'positions': positions or ['bridge/raw/' + (snapshot_hashes[-1] if snapshot_hashes else 'partial') + '.json'],
        'gaps': gaps,
        'complete': complete,
    }
    if stage == 'search':
        receipt['sort'] = p['sort']
    if complete and end_token:
        receipt['end'] = end_token
    if media_reviewed_keys is not None:
        receipt['media_verified'] = bool(media_reviewed_keys)
        receipt['media_reviewed_keys'] = media_reviewed_keys
        receipt['complete'] = False  # Carousel/comment media completion remains explicit.
        receipt.pop('end', None)
    if extra:
        receipt['gemini_review'] = extra
    return receipt


def review_one_task(project: Path, task_id: str, client: gc.GeminiClient, research_goal: str, *,
                    db_lock: threading.RLock, round_id: str | None = None,
                    auto_enqueue: bool = True, auto_expand_queries: bool = False,
                    expand_budget: list[int] | None = None, access_stopped: threading.Event | None = None,
                    deep_entity_threshold: int = 60, packet_limit: int = 150) -> dict:
    """Prepare packet under lock, call Gemini outside lock, commit verified receipt under lock."""
    project = Path(project).resolve()
    with db_lock, xp.project_lock(project):
        db = _open_project(project)
        try:
            task = db.task(task_id)
            stage = task['payload']['stage']
            packet = rounds.review_next(db, task_id, limit=packet_limit, round_id=round_id)
            media_items = _read_unreviewed_media_items(db, task) if stage == 'images' else []
            cards = _extract_cards_from_packet(packet) if stage in {'search', 'author'} else []
            latest_body = None
            if stage == 'body' and packet.get('snapshots'):
                latest_body = json.loads(Path(packet['snapshots'][-1]['file']).read_text(encoding='utf-8'))
        finally:
            db.close()

    # Execute network Gemini API call completely outside DB/project locks.
    triage_res = body_res = comment_res = None
    media_obs = []
    aliases: list[str] = []
    queries: list[str] = []
    authors: list[str] = []
    findings_records: list[dict] = []
    gaps: list[str] = []
    positions: list[str] = []
    model_used = client.config.fast_model
    summary = ''
    media_keys: list[str] | None = None

    if stage in {'search', 'author'}:
        triage_res = client.triage_search_cards(cards, research_goal, query=task['payload']['target'],
                                                sort=task['payload'].get('sort', ''))
        summary = triage_res['summary']
        model_used = triage_res['model']
        aliases = triage_res['discovered_aliases']
        queries = triage_res['discovered_queries']
        positions = [f'{c["sha256"][:12]}:{c["locator"]}' for c in cards[:30]] or ['cards/empty']
        if not (task['payload'].get('bridge') or {}).get('collection_end'):
            gaps.append('pagination_not_at_platform_end')
    elif stage == 'body':
        if latest_body is None:
            raise gc.GeminiClientError('BODY_SNAPSHOT_MISSING', f'No unread body snapshot for {task_id}')
        body_res = client.review_note_body(task['payload']['target'], latest_body, research_goal)
        summary = body_res['summary']
        model_used = body_res['model']
        aliases = body_res['discovered_aliases']
        authors = body_res['discovered_authors']
        gaps = list(body_res['gaps'])
        positions = ['/title', '/body', '/authors']
        for f in body_res['findings']:
            findings_records.append({
                'at': legacy.now(), 'task_id': task_id, 'stage': 'body',
                'note_id': task['payload']['target'], 'url': latest_body.get('url', ''),
                'source_hashes': [s['hash'] for s in packet.get('snapshots', [])],
                'reviewer': 'gemini', 'model': model_used, **f,
            })
    elif stage in {'roots', 'replies'}:
        use_deep = len(packet.get('items') or []) >= deep_entity_threshold
        comment_res = client.review_comment_packet(packet, research_goal, use_deep=use_deep)
        summary = comment_res['summary']
        model_used = comment_res['model']
        aliases = comment_res['discovered_aliases']
        authors = comment_res['discovered_authors']
        gaps = list(comment_res['gaps'])
        positions = [f'entity:{eid}' for eid in comment_res['reviewed_entity_ids'][:40]] or ['comments/empty']
        for f in comment_res['findings']:
            findings_records.append({
                'at': legacy.now(), 'task_id': task_id, 'stage': stage,
                'note_id': task['payload']['target'],
                'source_hashes': [s['hash'] for s in packet.get('snapshots', [])],
                'reviewer': 'gemini', 'model': model_used, **f,
            })
    elif stage == 'images':
        media_keys = []
        for item in media_items:
            obs = client.review_media_image(item['note_id'], item['position'], item['file'],
                                            item['sha256'], research_goal)
            media_obs.append(obs)
            model_used = obs['model']
            aliases.extend(obs['discovered_aliases'])
            if obs['readable'] and not obs['blank_or_unloaded']:
                media_keys.append(item['media_key'])
                positions.append(item['media_key'])
            else:
                gaps.append(f'{item["media_key"]}:unreadable_or_blank')
        if not media_obs:
            summary = 'No captured unreviewed image positions available for visual inspection.'
            gaps.append('no_captured_unreviewed_images')
        else:
            summary = '; '.join(f'pos {o["position"]}: {o["observation"][:120]}' for o in media_obs)
            gaps.append('comment_attachments_and_video_separate')
        for o in media_obs:
            findings_records.append({
                'at': legacy.now(), 'task_id': task_id, 'stage': 'images',
                'note_id': o['note_id'], 'position': o['position'], 'sha256': o['sha256'],
                'reviewer': 'gemini', 'model': o['model'], 'readable': o['readable'],
                'observation': o['observation'], 'ocr_key_quotes': o['ocr_key_quotes'],
            })
    else:
        raise gc.GeminiClientError('UNSUPPORTED_REVIEW_STAGE', f'Stage {stage} unsupported')

    with db_lock, xp.project_lock(project):
        db = _open_project(project)
        try:
            fresh_task = db.task(task_id)
            receipt = _build_receipt(
                db, project, fresh_task, packet,
                summary=summary, model=model_used, gaps=gaps, positions=positions,
                media_reviewed_keys=media_keys,
                extra={
                    'triage_count': len((triage_res or {}).get('decisions') or []),
                    'findings_count': len(findings_records),
                    'media_reviewed_count': len(media_keys or []),
                },
            )
            if stage == 'images' and media_items:
                receipt['source_file'] = media_items[0]['file']
            receipt_dir = _gemini_dir(project) / 'receipts'
            receipt_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            receipt_path = receipt_dir / f'{task_id}-{packet["id"][:16]}-{uuid.uuid4().hex[:8]}.json'
            legacy.write_json(receipt_path, receipt)
            committed = bridge.review(db, task_id, receipt_path)
            for rec in findings_records:
                _append_jsonl(_gemini_dir(project) / 'findings.jsonl', rec)
            _update_discoveries(project, task_id=task_id, stage=stage,
                                source_hashes=receipt['bridge_snapshot_hashes'],
                                aliases=aliases, queries=queries, authors=authors)
            allow_enqueue = auto_enqueue and not (access_stopped is not None and access_stopped.is_set())
            enqueued = _enqueue_downstream(
                db, project, stage=stage, task=fresh_task,
                triage_cards=cards, triage_result=triage_res, body_result=body_res,
                discovered_queries=queries, round_id=round_id,
                auto_enqueue=allow_enqueue, auto_expand_queries=auto_expand_queries,
                expand_budget=expand_budget,
            )
        finally:
            db.close()

    return {
        'event': 'review_committed',
        'task_id': task_id,
        'stage': stage,
        'model': model_used,
        'event_id': committed['event_id'],
        'status': committed['status'],
        'awaiting_review': committed['awaiting_review'],
        'findings_count': len(findings_records),
        'enqueued_tasks': enqueued,
    }


def _select_sticky_task(rows: list[dict], active_note: str | None, *,
                        search_round_robin: bool = False,
                        search_task_counts: dict[str, int] | None = None,
                        task_rank: dict[str, int] | None = None) -> dict:
    """Prefer finishing the currently open detail note (body->roots->replies) before switching tabs."""
    if active_note:
        same_note = [t for t in rows if t['payload'].get('target') == active_note
                     and t['payload'].get('stage') in {'body', 'roots', 'replies'}]
        if same_note:
            same_note.sort(key=lambda t: (STAGE_COLLECT_ORDER.get(t['payload']['stage'], 99), t.get('priority', 50), t['id']))
            return same_note[0]
    counts = search_task_counts or {}
    if search_round_robin and all(t['payload'].get('stage') == 'search' for t in rows):
        rows.sort(key=lambda t: (
            counts.get(t['id'], 0),
            t.get('turn', 0),
            task_rank[t['id']] if task_rank and t['id'] in task_rank else t.get('priority', 50),
            t['id'],
        ))
        return rows[0]
    if task_rank:
        rows.sort(key=lambda t: (
            t.get('turn', 0),
            task_rank.get(t['id'], 10**9),
            STAGE_COLLECT_ORDER.get(t['payload'].get('stage'), 99),
            t.get('priority', 50),
            t['id'],
        ))
        return rows[0]
    rows.sort(key=lambda t: (STAGE_COLLECT_ORDER.get(t['payload'].get('stage'), 99),
                             t.get('turn', 0), t.get('priority', 50), t['id']))
    return rows[0]


def _pick_next_collect_task(db: xp.Project, binding: dict, *, round_id: str | None,
                            include_media: bool, active_note: str | None,
                            stages: set[str] | None = None,
                            task_ids: list[str] | None = None,
                            search_round_robin: bool = False,
                            max_pages_per_search: int | None = None,
                            search_task_counts: dict[str, int] | None = None,
                            max_pages_per_thread: int | None = None,
                            thread_task_counts: dict[str, int] | None = None) -> tuple[dict | None, int]:
    allowed = set(rounds.task_ids(db, round_id)) if round_id else None
    selected_ids = set(task_ids) if task_ids is not None else None
    task_rank = {tid: i for i, tid in enumerate(task_ids)} if task_ids is not None else None
    counts = search_task_counts or {}
    t_counts = thread_task_counts or {}
    dispatch = native.dispatch_snapshot(db)
    allrows = [db.task(r[0], native_dispatch=dispatch) for r in db.db.execute("SELECT id FROM tasks WHERE kind='native'")]
    pending_reviews = sum(
        len(set((t['payload'].get('bridge') or {}).get('hashes') or [])
            - set((t['payload'].get('bridge') or {}).get('reviewed_hashes') or []))
        for t in allrows if t['status'] != 'complete'
    )
    rows = []
    for t in allrows:
        p = t['payload']
        stage = p.get('stage')
        if t['status'] != 'pending' or stage not in bridge.STAGES:
            continue
        if stages is not None and stage not in stages:
            continue
        if selected_ids is not None and t['id'] not in selected_ids:
            continue
        if stage in {'images', 'video'} and not include_media:
            continue
        if allowed is not None and t['id'] not in allowed:
            continue
        if stage == 'search' and max_pages_per_search is not None and counts.get(t['id'], 0) >= max_pages_per_search:
            continue
        if stage in {'roots', 'replies'} and max_pages_per_thread is not None and t_counts.get(t['id'], 0) >= max_pages_per_thread:
            continue
        if stage in {'roots', 'replies'}:
            t = bridge.sync_shared_comment_stall(db, t)
        p = t['payload']
        pr = p.get('bridge') or {}
        fault = pr.get('fault') or {}
        reply_scope = bridge.active_discovered_reply_scope(db, t) if stage == 'replies' else None
        repair = fault.get('code') == 'PAGINATION_STALLED' and not fault.get('recovery', {}).get('exhausted')
        vis_repair = bridge.background_visibility_candidate(t, binding)
        if fault.get('hold') and not (repair or vis_repair):
            continue
        if pr.get('awaiting_review') and not repair:
            continue
        if stage == 'body' and pr.get('hashes') and not (repair or vis_repair):
            continue
        if reply_scope and pr.get('discovered_reply_gap'):
            continue
        if stage == 'replies':
            roots = [x for x in allrows if x['payload'].get('target') == p['target'] and x['payload'].get('stage') == 'roots']
            if not reply_scope and roots and roots[0]['status'] != 'complete' and not bridge.root_pagination_ended(roots[0]['payload'].get('bridge') or {}):
                continue
        rows.append(t)
    if (binding.get('web_channel_authorization') or binding.get('web_parent_authorization')) and not binding.get('web_validation'):
        rows = [t for t in rows if t['payload']['stage'] == 'body']
    if not rows:
        return None, pending_reviews
    return _select_sticky_task(rows, active_note, search_round_robin=search_round_robin,
                               search_task_counts=counts, task_rank=task_rank), pending_reviews


def run_pipeline(project: Path, binding_name: str, *, research_goal: str = '',
                 mode: str = 'api-async', units: int = 40, max_seconds: int = 1800,
                 interval: float = 5.0, jitter: float = 1.2, review_workers: int = 4,
                 max_review_backlog: int = 20, round_id: str | None = None,
                 auto_enqueue: bool = True, auto_expand_queries: bool = False,
                 max_expanded_queries: int = 0, include_media: bool = False,
                 stages: set[str] | None = None, task_ids: list[str] | None = None,
                 search_round_robin: bool = False, max_pages_per_search: int | None = None,
                 max_pages_per_thread: int | None = None,
                 allow_unsettled_page1: bool = False,
                 cooldown_every: int = 12, cooldown_seconds: float = 18.0,
                 auto_attach_sources: bool = True, auto_recheck: bool = True,
                 fallback_bindings: list[str] | None = None,
                 deep_options: dict | None = None, client: gc.GeminiClient | None = None,
                 driver=None, emit=None, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Run dual-track async collection + parallel Gemini review (or collect-only / review-only)."""
    if mode not in {'api-async', 'collect-only', 'review-only'}:
        raise legacy.ResearchError('Mode must be api-async, collect-only, or review-only')
    if not 1 <= units <= 500 or not 1 <= max_seconds <= 7200 or interval < 3.0 or jitter < 0 or jitter > interval:
        raise legacy.ResearchError('Invalid pipeline budget or pacing interval')
    if cooldown_every < 0 or cooldown_seconds < 0:
        raise legacy.ResearchError('Invalid polite cooldown interval')
    if max_pages_per_search is not None and (not isinstance(max_pages_per_search, int) or not 1 <= max_pages_per_search <= 50):
        raise legacy.ResearchError('Invalid max_pages_per_search budget')
    if max_pages_per_thread is not None and (not isinstance(max_pages_per_thread, int) or not 1 <= max_pages_per_thread <= 50):
        raise legacy.ResearchError('Invalid max_pages_per_thread budget')
    if not 1 <= review_workers <= 16 or max_review_backlog < 1:
        raise legacy.ResearchError('Invalid reviewer worker count or backlog threshold')

    project = Path(project).resolve()
    enable_wal(project)
    journal_path = _gemini_dir(project) / 'pipeline-journal.jsonl'
    pause_file = project / 'bridge' / 'PAUSE'
    db_lock = threading.RLock()
    state_lock = threading.Lock()
    stop_event = threading.Event()
    access_stopped = threading.Event()
    collector_done = threading.Event()
    review_progress_event = threading.Event()
    in_flight: set[str] = set()
    failed_reviews: set[str] = set()
    expand_budget = [max(0, int(max_expanded_queries))]
    started = clock()

    stats = {
        'mode': mode,
        'units_collected': 0,
        'reviews_committed': 0,
        'review_errors': 0,
        'findings_extracted': 0,
        'tasks_enqueued': 0,
        'backpressure_waits': 0,
        'polite_cooldowns': 0,
        'stop_reason': '',
    }

    def record_event(ev: dict) -> None:
        entry = {'at': legacy.now(), **ev}
        with state_lock:
            _append_jsonl(journal_path, entry)
        if emit:
            emit(entry)

    if mode in {'api-async', 'review-only'}:
        client = client or gc.GeminiClient()
        if not research_goal.strip():
            raise legacy.ResearchError('Research goal is required for Gemini review modes')

    active_futures: set[Future] = set()

    def review_worker_loop(executor: ThreadPoolExecutor) -> None:
        while True:
            # Harvest finished futures.
            done_futs = {f for f in list(active_futures) if f.done()}
            for fut in done_futs:
                active_futures.discard(fut)
                tid_done = getattr(fut, '_xhs_task_id', '')
                with state_lock:
                    in_flight.discard(tid_done)
                try:
                    res = fut.result()
                    with state_lock:
                        stats['reviews_committed'] += 1
                        stats['findings_extracted'] += res.get('findings_count', 0)
                        stats['tasks_enqueued'] += len(res.get('enqueued_tasks') or [])
                    record_event(res)
                except Exception as exc:
                    with state_lock:
                        stats['review_errors'] += 1
                        if tid_done:
                            failed_reviews.add(tid_done)
                    record_event({'event': 'review_error', 'task_id': tid_done,
                                  'code': getattr(exc, 'code', type(exc).__name__),
                                  'detail': gc.sanitize_error_text(str(exc))})
                review_progress_event.set()

            # Submit new reviewable tasks while capacity exists.
            submitted = 0
            if len(active_futures) < review_workers and not (stop_event.is_set() and not active_futures and collector_done.is_set()):
                with db_lock, xp.project_lock(project):
                    db = _open_project(project)
                    try:
                        with state_lock:
                            skip = set(in_flight) | set(failed_reviews)
                        ready = find_reviewable_tasks(db, round_id=round_id, include_media=include_media, skip_ids=skip)
                    finally:
                        db.close()
                for task in ready:
                    if len(active_futures) >= review_workers:
                        break
                    tid = task['id']
                    with state_lock:
                        if tid in in_flight:
                            continue
                        in_flight.add(tid)
                    fut = executor.submit(
                        review_one_task, project, tid, client, research_goal,
                        db_lock=db_lock, round_id=round_id, auto_enqueue=auto_enqueue,
                        auto_expand_queries=auto_expand_queries, expand_budget=expand_budget,
                        access_stopped=access_stopped,
                    )
                    fut._xhs_task_id = tid
                    active_futures.add(fut)
                    submitted += 1

            if collector_done.is_set() and not active_futures and submitted == 0:
                break
            if clock() - started >= max_seconds and not active_futures:
                break
            sleep(0.15)

    def collector_loop() -> None:
        if mode == 'review-only':
            collector_done.set()
            return
        if pause_file.exists():
            stats['stop_reason'] = 'paused_requested'
            collector_done.set()
            return
        if auto_attach_sources:
            att = auto_attach_observed_sources(project, task_ids=task_ids)
            if att['attached']:
                stats['sources_attached'] = att['attached']
                record_event({'event': 'observed_sources_attached', 'count': att['attached'],
                              'task_ids': [i['task_id'] for i in att['items']]})
        active_binding = binding_name
        auto_recheck_used = False
        window_recovery_checks = 0
        remaining_fallbacks = []
        for fb in (fallback_bindings or []):
            if fb and fb != binding_name and fb not in remaining_fallbacks:
                remaining_fallbacks.append(fb)
        blocked_uids: set[str] = set()
        blocked_contexts: set[str] = set()
        blocked_guard_keys: set[str] = set()
        stats['active_binding'] = active_binding
        stats['failovers'] = []
        stats['tried_bindings'] = [active_binding]
        b = bridge.load_binding(project, active_binding)
        owned_driver = driver is None
        drv = driver or bridge.Driver(b['runtime'])

        def _record_blocked(cur_b: dict) -> None:
            if cur_b.get('account_uid'):
                blocked_uids.add(cur_b['account_uid'])
            if cur_b.get('context_id'):
                blocked_contexts.add(cur_b['context_id'])
            if cur_b.get('profile_guard_key'):
                blocked_guard_keys.add(cur_b['profile_guard_key'])

        def _try_failover(cur_b: dict, cur_name: str, reason: str, stop_detail: str, task_id: str | None = None):
            nonlocal active_binding, auto_recheck_used
            _record_blocked(cur_b)
            while remaining_fallbacks:
                cand = remaining_fallbacks.pop(0)
                try:
                    cb = bridge.load_binding(project, cand)
                except Exception as load_exc:
                    record_event({'event': 'binding_failover_skipped', 'binding': cand, 'reason': str(load_exc)})
                    continue
                if cb.get('state') != 'ready':
                    record_event({'event': 'binding_failover_skipped', 'binding': cand, 'reason': f"state={cb.get('state')}"})
                    continue
                if (cb.get('account_uid') in blocked_uids
                        or cb.get('context_id') in blocked_contexts
                        or cb.get('profile_guard_key') in blocked_guard_keys):
                    record_event({'event': 'binding_failover_skipped', 'binding': cand, 'reason': 'shares_blocked_identity'})
                    continue
                try:
                    bridge.check_binding_stops(project, cb)
                except legacy.ResearchError as stop_exc:
                    record_event({'event': 'binding_failover_skipped', 'binding': cand, 'reason': getattr(stop_exc, 'code', str(stop_exc))})
                    continue
                nonlocal_drv = drv
                if owned_driver and cb.get('runtime') != cur_b.get('runtime'):
                    try:
                        nonlocal_drv.close()
                    except Exception:
                        pass
                    nonlocal_drv = bridge.Driver(cb['runtime'])
                active_binding = cand
                auto_recheck_used = False
                stats['active_binding'] = cand
                stats['tried_bindings'].append(cand)
                fo = {
                    'from_binding': cur_name,
                    'to_binding': cand,
                    'from_context_id': cur_b.get('context_id'),
                    'to_context_id': cb.get('context_id'),
                    'reason': reason,
                    **({'task_id': task_id} if task_id else {}),
                }
                stats['failovers'].append(fo)
                record_event({'event': 'binding_failover', **fo,
                              **({'stop_detail': stop_detail} if stop_detail and stop_detail != reason else {})})
                return True, cb, nonlocal_drv
            return False, cur_b, drv

        def _stop_or_failover(cur_b: dict, reason: str, stop_detail: str, task_id: str | None = None, *, event_name: str = 'access_stop_or_blocked') -> bool:
            nonlocal b, drv
            switched, new_b, new_drv = _try_failover(cur_b, active_binding, reason, stop_detail, task_id=task_id)
            if switched:
                b = new_b
                drv = new_drv
                return True
            access_stopped.set()
            stop_event.set()
            stats['stop_reason'] = reason
            if stop_detail and stop_detail != reason:
                stats['stop_detail'] = stop_detail
            ev = {'event': event_name, 'reason': reason}
            if stop_detail and stop_detail != reason:
                ev['stop_detail'] = stop_detail
            if task_id:
                ev['task_id'] = task_id
            record_event(ev)
            return False

        validated_deep = bridge._validate_deep_options(deep_options or DEFAULT_DEEP_OPTIONS)
        active_note: str | None = None
        idle_polls = 0
        search_task_counts: dict[str, int] = {}
        thread_task_counts: dict[str, int] = {}
        try:
            # Preflight active binding health so a stopped primary cleanly fails over before unit 1.
            preflight_reason = None
            preflight_detail = ''
            if b.get('state') != 'ready':
                preflight_reason = 'BINDING_NOT_READY'
                preflight_detail = f"state={b.get('state')}"
            else:
                try:
                    bridge.check_binding_stops(project, b)
                except legacy.ResearchError as pre_exc:
                    preflight_reason = 'SHARED_STOP' if isinstance(pre_exc, legacy.StopRun) else getattr(pre_exc, 'code', 'CONNECTOR_ERROR')
                    preflight_detail = str(pre_exc)
            if preflight_reason and not _stop_or_failover(b, preflight_reason, preflight_detail):
                return
            while stats['units_collected'] < units and clock() - started < max_seconds:
                if pause_file.exists():
                    stats['stop_reason'] = 'paused_requested'
                    break
                if stop_event.is_set():
                    stats['stop_reason'] = stats['stop_reason'] or 'stop_requested'
                    break
                with db_lock, xp.project_lock(project):
                    db = _open_project(project)
                    try:
                        b = bridge.load_binding(project, active_binding)
                        task, pending_reviews = _pick_next_collect_task(
                            db, b, round_id=round_id, include_media=include_media,
                            active_note=active_note, stages=stages, task_ids=task_ids,
                            search_round_robin=search_round_robin,
                            max_pages_per_search=max_pages_per_search,
                            search_task_counts=search_task_counts,
                            max_pages_per_thread=max_pages_per_thread,
                            thread_task_counts=thread_task_counts)
                    finally:
                        db.close()
                if pending_reviews >= max_review_backlog:
                    if mode == 'collect-only':
                        stats['stop_reason'] = 'review_backlog_backpressure'
                        break
                    with state_lock:
                        stats['backpressure_waits'] += 1
                    record_event({'event': 'backpressure_wait', 'pending_reviews': pending_reviews,
                                  'max_review_backlog': max_review_backlog})
                    review_progress_event.clear()
                    review_progress_event.wait(timeout=0.5)
                    continue
                if task is None:
                    with state_lock:
                        reviewers_busy = bool(active_futures or in_flight)
                        failed_count = len(failed_reviews)
                    unfailed_pending = max(0, pending_reviews - failed_count)
                    if mode == 'api-async' and (reviewers_busy or unfailed_pending > 0) and idle_polls < 60:
                        idle_polls += 1
                        review_progress_event.clear()
                        review_progress_event.wait(timeout=0.25)
                        continue
                    # Bounded local continuation is separate from account verification.
                    # The saved scope still includes held and unreviewed tasks.
                    if window_recovery_checks < 2 and max_seconds - (clock() - started) >= 30:
                        from xhs_pipeline_visibility import recover_pending
                        window_recovery_checks += 1
                        try:
                            recovery = recover_pending(project, active_binding, task_ids)
                        except legacy.ResearchError as exc:
                            w_reason = getattr(exc, 'code', 'SHARED_STOP')
                            w_detail = gc.sanitize_error_text(str(exc))
                            if _stop_or_failover(b, w_reason, w_detail, event_name='window_continuation_stopped'):
                                continue
                            break
                        if recovery.get('attempted') or recovery.get('probe'):
                            record_event({'event': 'local_window_continuation', **recovery})
                        if (recovery.get('probe') or {}).get('snapshot'):
                            continue
                    stats['stop_reason'] = 'no_runnable_tasks'
                    break
                idle_polls = 0
                stage = task['payload']['stage']
                unit_start = clock()
                try:
                    if stage in {'images', 'video'}:
                        from xhs_bridge_media import collect_inventory
                        with db_lock, xp.project_lock(project):
                            db = _open_project(project)
                            try:
                                r = collect_inventory(db, active_binding, task, drv)
                            finally:
                                db.close()
                    else:
                        with bridge.lease(project, b) as keys:
                            try:
                                with db_lock, xp.project_lock(project):
                                    db = _open_project(project)
                                    try:
                                        if bridge.background_visibility_candidate(task, b):
                                            r = bridge.collect_background_visibility_probe(
                                                db, b, drv, task, 'Gemini pipeline background visibility check')
                                        elif (task['payload'].get('bridge') or {}).get('fault', {}).get('code') == 'PAGINATION_STALLED':
                                            r = bridge.repair_pagination(db, b, drv, task)
                                        else:
                                            r = bridge.collect_one(
                                                db, b, drv, task, fast_mode=True,
                                                deep_options=validated_deep,
                                                allow_unsettled_page1=allow_unsettled_page1,
                                            )
                                    finally:
                                        db.close()
                            except Exception as exc:
                                bridge.save_failure(project, active_binding, b, exc, keys)
                                raise
                            b['state'] = 'ready'
                            b['last_success'] = {'task': task['id'], 'at': legacy.now()}
                            bridge.save_binding(project, active_binding, b)
                except legacy.CollectionBusy:
                    sleep(min(interval, 2.0))
                    continue
                except legacy.ResearchError as exc:
                    reason = 'SHARED_STOP' if isinstance(exc, legacy.StopRun) else getattr(exc, 'code', 'CONNECTOR_ERROR')
                    stop_detail = str(exc)
                    if reason in bridge.LOCAL_FAULTS:
                        with db_lock, xp.project_lock(project):
                            db = _open_project(project)
                            try:
                                bridge.hold_task(db, task['id'], reason)
                            finally:
                                db.close()
                        r = {'local_gap': reason}
                    elif (reason == 'UNEXPECTED_TARGET_CHANGE' and b.get('allow_home_restore')
                          and b.get('tabs', {}).get('search' if stage == 'search' else 'detail', {}).get('owned') is True):
                        role = 'search' if stage == 'search' else 'detail'
                        restored = False
                        try:
                            with bridge.lease(project, b):
                                bridge.restore_owned_home(project, active_binding, b, drv, role)
                            with db_lock, xp.project_lock(project):
                                db = _open_project(project)
                                try:
                                    bridge.hold_task(db, task['id'], 'UNEXPECTED_TARGET_CHANGE')
                                finally:
                                    db.close()
                            b['state'] = 'ready'
                            b.pop('last_error', None)
                            bridge.save_binding(project, active_binding, b)
                            record_event({'event': 'owned_home_restored', 'task_id': task['id'], 'role': role})
                            r = {'local_gap': 'UNEXPECTED_TARGET_CHANGE', 'restored_original_target': True}
                            restored = True
                        except Exception as restore_exc:
                            reason = 'SHARED_STOP' if isinstance(restore_exc, legacy.StopRun) else getattr(restore_exc, 'code', reason)
                            stop_detail = str(restore_exc)
                        if not restored:
                            if _stop_or_failover(b, reason, stop_detail, task['id']):
                                continue
                            break
                    elif (isinstance(exc, legacy.StopRun) and stop_detail == 'MANUAL_VALIDATOR_CHANGED'
                          and auto_recheck and not auto_recheck_used):
                        auto_recheck_used = True
                        try:
                            import xhs_manual_tab_recovery as manual_recovery
                            rechecked = manual_recovery.auto_recheck(project, active_binding)
                            prev_binding = active_binding
                            active_binding = rechecked['binding']
                            stats['active_binding'] = active_binding
                            stats['auto_rechecked_from'] = prev_binding
                            record_event({'event': 'auto_recheck_succeeded', 'previous_binding': prev_binding,
                                          'active_binding': active_binding, 'reason': stop_detail,
                                          'task_id': task['id']})
                            continue
                        except Exception as re_exc:
                            stats['auto_recheck_error'] = gc.sanitize_error_text(str(re_exc))
                            if _stop_or_failover(b, reason, stop_detail, task['id']):
                                continue
                            break
                    else:
                        if _stop_or_failover(b, reason, stop_detail, task['id']):
                            continue
                        break

                with db_lock, xp.project_lock(project):
                    db = _open_project(project)
                    try:
                        db.db.execute('UPDATE tasks SET turn=turn+1 WHERE id=?', (task['id'],))
                        db.db.commit()
                    finally:
                        db.close()
                if stage in {'body', 'roots', 'replies'}:
                    active_note = task['payload']['target']
                if stage == 'search':
                    search_task_counts[task['id']] = search_task_counts.get(task['id'], 0) + 1
                if stage in {'roots', 'replies'}:
                    thread_task_counts[task['id']] = thread_task_counts.get(task['id'], 0) + 1
                stats['units_collected'] += 1
                record_event({'event': 'unit_collected', 'task_id': task['id'], 'stage': stage,
                              'target': task['payload']['target'], 'elapsed_s': round(clock() - unit_start, 3),
                              'local_gap': r.get('local_gap'), 'snapshot': r.get('snapshot')})
                if stats['units_collected'] < units and clock() - started < max_seconds:
                    wait_s = max(3.0, interval + random.uniform(-jitter, jitter)) if jitter else interval
                    if r.get('local_gap') == 'CONTENT_LOADING':
                        wait_s = min(60.0, wait_s * 1.5)
                    if cooldown_every > 0 and cooldown_seconds > 0 and stats['units_collected'] % cooldown_every == 0:
                        cd_s = round(cooldown_seconds * random.uniform(0.8, 1.25), 2)
                        stats['polite_cooldowns'] += 1
                        record_event({'event': 'polite_cooldown', 'units_collected': stats['units_collected'], 'sleep_seconds': cd_s})
                        wait_s += cd_s
                    deadline = clock() + wait_s
                    while clock() < deadline:
                        if pause_file.exists() or stop_event.is_set():
                            break
                        sleep(min(0.25, max(0.0, deadline - clock())))
            if not stats['stop_reason']:
                stats['stop_reason'] = 'unit_budget' if stats['units_collected'] >= units else 'time_budget'
        finally:
            if owned_driver:
                drv.close()
            collector_done.set()

    try:
        if mode == 'collect-only':
            collector_loop()
        else:
            with ThreadPoolExecutor(max_workers=review_workers) as executor:
                collector_thread = threading.Thread(target=collector_loop, daemon=True)
                collector_thread.start()
                review_worker_loop(executor)
                collector_thread.join(timeout=10)
    except KeyboardInterrupt:
        stop_event.set()
        stats['stop_reason'] = 'user_interrupted'
        if not pause_file.exists():
            legacy.write_json(pause_file, {'at': legacy.now(), 'reason': 'user_interrupted'})

    summary = {
        'event': 'pipeline_summary',
        'project': str(project),
        'wall_seconds': round(clock() - started, 3),
        'access_stopped': access_stopped.is_set(),
        **stats,
    }
    from xhs_pipeline_visibility import write_pending_scope
    summary['pending_scope'] = write_pending_scope(project, task_ids)
    record_event(summary)
    return summary


def export_review_batch(project: Path, output_path: Path, *, limit: int = 8,
                        round_id: str | None = None, include_media: bool = True,
                        packet_limit: int = 150, overwrite: bool = False,
                        task_ids: set[str] | list[str] | None = None,
                        stages: set[str] | None = None) -> dict:
    """Export unread review packets for Antigravity run_workflow parallel subagent review."""
    project = Path(project).resolve()
    out = Path(output_path)
    if out.is_symlink() or (out.exists() and not overwrite):
        raise legacy.ResearchError('Export destination already exists; pick a unique file')
    with xp.project_lock(project):
        db = _open_project(project)
        try:
            tasks = find_reviewable_tasks(db, round_id=round_id, include_media=include_media,
                                          task_ids=task_ids, stages=stages)[:limit]
            items = []
            for task in tasks:
                stage = task['payload']['stage']
                packet = rounds.review_next(db, task['id'], limit=packet_limit, round_id=round_id)
                entry = {
                    'task_id': task['id'],
                    'stage': stage,
                    'target': task['payload']['target'],
                    'sort': task['payload'].get('sort', ''),
                    'packet_id': packet['id'],
                    'packet_file': packet['file'],
                    'more_entities': packet['more_entities'],
                    'snapshot_hashes': [s['hash'] for s in packet.get('snapshots', [])],
                }
                if stage in {'search', 'author'}:
                    entry['cards'] = _extract_cards_from_packet(packet)
                    if stage == 'author' and packet.get('snapshots'):
                        snap = json.loads(Path(packet['snapshots'][-1]['file']).read_text(encoding='utf-8'))
                        if isinstance(snap.get('profile'), dict):
                            entry['profile'] = snap['profile']
                elif stage == 'body' and packet.get('snapshots'):
                    snap = json.loads(Path(packet['snapshots'][-1]['file']).read_text(encoding='utf-8'))
                    entry['body_snapshot'] = {k: snap.get(k) for k in ('url', 'title', 'body', 'publishDate', 'authors', 'media')}
                elif stage in {'roots', 'replies'}:
                    entry['compact_review'] = rounds.compact_review(packet)
                elif stage == 'images':
                    entry['media_items'] = _read_unreviewed_media_items(db, task)
                items.append(entry)
        finally:
            db.close()
    payload = {
        'format': 'xhs-gemini-hybrid-batch-v1',
        'created_at': legacy.now(),
        'project': str(project),
        'round_id': round_id,
        'task_count': len(items),
        'tasks': items,
    }
    legacy.write_json(out, payload)
    return {'output': str(out), 'task_count': len(items), 'task_ids': [i['task_id'] for i in items]}


def _format_comment_item_md(lines: list[str], item: dict, sources_map: dict, *, prefix: str = '-') -> None:
    src_alias = item.get('source', '')
    src_hash = sources_map.get(src_alias, '')
    meta = [
        f"id=`{item.get('id', '')}`",
        f"locator=`{item.get('locator', '')}`",
        f"sha256=`{src_hash}`",
        f"author=`{item.get('author', '')}`",
        f"uid=`{item.get('author_uid') or ''}`",
    ]
    if item.get('time'):
        meta.append(f"time=`{item['time']}`")
    if item.get('parent_id'):
        meta.append(f"parent_id=`{item['parent_id']}`")
    if item.get('reply_to'):
        meta.append(f"reply_to=`{item['reply_to']}`")
    if item.get('images'):
        meta.append(f"images={len(item['images'])}")
    lines.append(f"{prefix} {' | '.join(meta)}")
    lines.append(f"  {item.get('text', '')}")


def render_review_batch(batch_path: Path, output_path: Path | None = None, *, overwrite: bool = False) -> dict:
    """Render an export-review-batch JSON file as complete verbatim Markdown without truncation."""
    batch_file = Path(batch_path)
    if batch_file.is_symlink() or not batch_file.is_file():
        raise legacy.ResearchError('Existing regular batch JSON file required')
    data = json.loads(batch_file.read_text(encoding='utf-8'))
    tasks = data.get('tasks') if isinstance(data, dict) else None
    if not isinstance(tasks, list):
        raise legacy.ResearchError('Batch JSON requires a "tasks" list exported by export-review-batch')

    lines = [
        f"# 待审读批次全文视图 (tasks={len(tasks)})",
        f"- project: `{data.get('project', '')}`",
        f"- round_id: `{data.get('round_id') or ''}`",
        f"- created_at: `{data.get('created_at', '')}`",
        "",
    ]
    for idx, t in enumerate(tasks, 1):
        stage = t.get('stage', '')
        lines.append(
            f"## [{idx}] stage=`{stage}` target=`{t.get('target', '')}` "
            f"task_id=`{t.get('task_id', '')}` packet_id=`{t.get('packet_id', '')}`"
        )
        lines.append(f"- packet_file: `{t.get('packet_file', '')}`")
        lines.append(f"- snapshot_hashes: `{json.dumps(t.get('snapshot_hashes') or [], ensure_ascii=False)}`")
        if stage in {'search', 'author'}:
            if isinstance(t.get('profile'), dict):
                lines.append(f"- profile: `{json.dumps(t['profile'], ensure_ascii=False)}`")
            for c_idx, card in enumerate(t.get('cards') or [], 1):
                lines.append(
                    f"  {c_idx}. locator=`{card.get('locator', '')}` note_id=`{card.get('note_id', '')}` "
                    f"sha256=`{card.get('sha256', '')}` author=`{card.get('author', '')}` "
                    f"title={json.dumps(card.get('title', ''), ensure_ascii=False)} url={card.get('url', '')}"
                )
                if card.get('text'):
                    lines.append(f"     text: {card['text']}")
        elif stage == 'body':
            bs = t.get('body_snapshot') or {}
            lines.append(f"- url: {bs.get('url', '')}")
            lines.append(f"- publishDate: `{bs.get('publishDate', '')}`")
            lines.append(f"- title: {bs.get('title', '')}")
            lines.append(f"- authors: `{json.dumps(bs.get('authors') or [], ensure_ascii=False)}`")
            lines.append(f"- media_count: {len(bs.get('media') or [])}")
            lines.append("")
            lines.append(bs.get('body') or '')
        elif stage in {'roots', 'replies'}:
            cr = t.get('compact_review') or {}
            sources_map = cr.get('sources') or {}
            for item in cr.get('items') or []:
                _format_comment_item_md(lines, item, sources_map)
            for label, ctx_key in (('parent_context', 'parent_context'), ('reply_target_context', 'reply_target_context')):
                ctx = cr.get(ctx_key) or {}
                if ctx:
                    lines.append(f"- {label}:")
                    for pid_key, versions in ctx.items():
                        for ver in versions:
                            cbody = ver.get('content') or {}
                            synth = dict(cbody, id=pid_key, source=ver.get('source', ''), locator=ver.get('locator', ''))
                            _format_comment_item_md(lines, synth, sources_map, prefix='  -')
        elif stage == 'images':
            for m in t.get('media_items') or []:
                lines.append(
                    f"- media_key=`{m.get('media_key', '')}` pos={m.get('position')} "
                    f"sha256=`{m.get('sha256', '')}` comment_id=`{m.get('comment_id', '')}` file=`{m.get('file', '')}`"
                )
        lines.append("")

    md = '\n'.join(lines)
    if output_path is not None:
        out = Path(output_path)
        if out.is_symlink() or (out.exists() and not overwrite):
            raise legacy.ResearchError('Render destination already exists; pass --overwrite or pick a unique file')
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding='utf-8')
        return {'output': str(out), 'task_count': len(tasks), 'chars': len(md)}
    return {'task_count': len(tasks), 'markdown': md}


def check_manifest(project: Path, manifest_path: Path) -> dict:
    """Read-only check of a manifest against SQLite native tasks: deduplication and unreviewed body dependencies."""
    project = Path(project).resolve()
    mpath = Path(manifest_path)
    manifest = xp.load(mpath)
    units = manifest.get('units')
    if not isinstance(units, list):
        raise legacy.ResearchError('Manifest JSON requires a "units" list')

    db = native.open_lookup_project(project)
    try:
        existing_by_key: dict[str, sqlite3.Row] = {}
        for row in db.db.execute("SELECT id, entity_key, status, review_status FROM tasks WHERE kind='native'"):
            existing_by_key[row['entity_key']] = row
        migrations: dict[str, str] = {}
        if db.db.execute("SELECT 1 FROM sqlite_master WHERE name='native_scope_migrations'").fetchone():
            for row in db.db.execute("SELECT old_key, new_key FROM native_scope_migrations"):
                migrations[row['old_key']] = row['new_key']
                migrations[row['new_key']] = row['new_key']
        body_unread_by_target: dict[str, list[dict]] = {}
        for row in db.db.execute("SELECT id, status, review_status, payload FROM tasks WHERE kind='native' AND json_extract(payload, '$.stage')='body'"):
            p = json.loads(row['payload'])
            br = p.get('bridge') or {}
            known = list(dict.fromkeys(br.get('hashes') or []))
            reviewed = set(br.get('reviewed_hashes') or [])
            unread = [h for h in known if h not in reviewed]
            if unread or br.get('awaiting_review'):
                body_unread_by_target.setdefault(p.get('target', ''), []).append({
                    'body_task_id': row['id'],
                    'status': row['status'],
                    'review_status': row['review_status'],
                    'unread_hashes': unread,
                })
    finally:
        db.close()

    new_units = []
    existing_pending = []
    existing_complete = []
    existing_other = []
    duplicate_keys_in_manifest = []
    body_unreviewed_conflicts = []
    seen_keys: dict[str, int] = {}

    for idx, unit in enumerate(units):
        stage = unit.get('stage')
        target = unit.get('target')
        sort = unit.get('sort', '')
        raw_key = xp.dumps([stage, target, sort])
        if raw_key in migrations:
            stage = 'identity'
        key_parts = [stage, target, sort]
        if stage == 'search' and (unit.get('note_type') or unit.get('time_window')):
            key_parts.append({'note_type': unit.get('note_type') or '', 'time_window': unit.get('time_window') or ''})
        key = xp.dumps(key_parts)
        if key in seen_keys:
            duplicate_keys_in_manifest.append({'index': idx, 'first_index': seen_keys[key], 'stage': stage, 'target': target, 'sort': sort})
        else:
            seen_keys[key] = idx
        info = {'index': idx, 'stage': stage, 'target': target, 'sort': sort, 'entity_key': key}
        row = existing_by_key.get(key)
        if row is None:
            new_units.append(info)
        else:
            matched = {**info, 'task_id': row['id'], 'status': row['status'], 'review_status': row['review_status']}
            if row['status'] == 'pending':
                existing_pending.append(matched)
            elif row['status'] == 'complete':
                existing_complete.append(matched)
            else:
                existing_other.append(matched)
        if stage in {'roots', 'replies'}:
            for conflict in body_unread_by_target.get(target or '', []):
                body_unreviewed_conflicts.append({
                    'index': idx,
                    'stage': stage,
                    'target': target,
                    **conflict,
                })

    return {
        'project': str(project),
        'total_units': len(units),
        'new_count': len(new_units),
        'existing_pending_count': len(existing_pending),
        'existing_complete_count': len(existing_complete),
        'existing_other_count': len(existing_other),
        'new_units': new_units,
        'existing_pending': existing_pending,
        'existing_complete': existing_complete,
        'existing_other': existing_other,
        'duplicate_keys_in_manifest': duplicate_keys_in_manifest,
        'body_unreviewed_conflicts': body_unreviewed_conflicts,
        'safe_to_import_without_duplicates': not existing_pending and not existing_complete and not existing_other and not duplicate_keys_in_manifest,
    }


def commit_review_batch(project: Path, results_path: Path, *, auto_enqueue: bool = True,
                        round_id: str | None = None, model_label: str = 'antigravity-gemini-hybrid') -> dict:
    """Validate grounded results produced by Antigravity parallel agents and commit receipts."""
    project = Path(project).resolve()
    data = json.loads(Path(results_path).read_text(encoding='utf-8'))
    results = data.get('results') if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise legacy.ResearchError(
            'Batch results file requires a top-level "results" list: '
            '{"results": [{"task_id": "...", "packet_id": "...", "review": {...}}]}'
        )
    committed_items = []
    errors = []
    for entry in results:
        if not isinstance(entry, dict):
            errors.append({
                'task_id': None,
                'code': 'SCHEMA_ERROR',
                'detail': 'Each item in results must be an object with task_id, packet_id, and review.',
            })
            continue
        tid = entry.get('task_id')
        pid = entry.get('packet_id')
        review_body = entry.get('review')
        if not isinstance(tid, str) or not tid or not isinstance(pid, str) or not pid or not isinstance(review_body, dict):
            errors.append({
                'task_id': tid if isinstance(tid, str) else None,
                'code': 'SCHEMA_ERROR',
                'detail': 'Each result requires string task_id, string packet_id, and object review.',
            })
            continue
        try:
            with xp.project_lock(project):
                db = _open_project(project)
                try:
                    task = db.task(tid)
                    stage = task['payload']['stage']
                    row = db.db.execute('SELECT body FROM review_packets WHERE id=? AND task_id=?', (pid, tid)).fetchone()
                    if not row:
                        raise gc.GeminiClientError('UNKNOWN_PACKET', f'Packet {pid} not found for {tid}')
                    packet = json.loads(row['body'])
                    triage_res = body_res = comment_res = None
                    cards = []
                    findings = []
                    aliases = []
                    queries = []
                    authors = []
                    gaps = []
                    positions = []
                    media_keys = None
                    media_items = []
                    if stage in {'search', 'author'}:
                        cards = _extract_cards_from_packet(packet)
                        triage_res = gc.validate_triage_result(review_body, cards)
                        summary = triage_res['summary']
                        aliases = triage_res['discovered_aliases']
                        queries = triage_res['discovered_queries']
                        positions = [f'{c["sha256"][:12]}:{c["locator"]}' for c in cards[:30]] or ['cards/empty']
                        if not (task['payload'].get('bridge') or {}).get('collection_end'):
                            gaps.append('pagination_not_at_platform_end')
                    elif stage == 'body':
                        snap = json.loads(Path(packet['snapshots'][-1]['file']).read_text(encoding='utf-8'))
                        body_res = gc.validate_body_review_result(review_body, snap)
                        summary = body_res['summary']
                        aliases = body_res['discovered_aliases']
                        authors = body_res['discovered_authors']
                        gaps = list(body_res['gaps'])
                        positions = ['/title', '/body', '/authors']
                        findings = [{**f, 'at': legacy.now(), 'task_id': tid, 'stage': 'body',
                                     'note_id': task['payload']['target'], 'reviewer': 'gemini', 'model': model_label}
                                    for f in body_res['findings']]
                    elif stage in {'roots', 'replies'}:
                        normalized_body = dict(review_body) if isinstance(review_body, dict) else {}
                        if not normalized_body.get('reviewed_entity_ids'):
                            pkt_items = packet.get('items') or []
                            normalized_body['reviewed_entity_ids'] = list(dict.fromkeys(
                                it['entity_id'] for it in pkt_items
                                if isinstance(it, dict) and it.get('entity_id')
                            ))
                        comment_res = gc.validate_comment_packet_result(normalized_body, packet)
                        summary = comment_res['summary']
                        aliases = comment_res['discovered_aliases']
                        authors = comment_res['discovered_authors']
                        gaps = list(comment_res['gaps'])
                        positions = [f'entity:{e}' for e in comment_res['reviewed_entity_ids'][:40]] or ['comments/empty']
                        findings = [{**f, 'at': legacy.now(), 'task_id': tid, 'stage': stage,
                                     'note_id': task['payload']['target'], 'reviewer': 'gemini', 'model': model_label}
                                    for f in comment_res['findings']]
                    elif stage == 'images':
                        media_items = _read_unreviewed_media_items(db, task)
                        by_key = {m['media_key']: m for m in media_items}
                        by_pos = {m['position']: m for m in media_items if m['media_key'].startswith('body:')}
                        media_keys = []
                        obs_list = review_body.get('images') if isinstance(review_body, dict) else None
                        if not isinstance(obs_list, list) or not obs_list:
                            raise gc.GeminiClientError('GROUNDING_MEDIA_REQUIRED', 'images list required')
                        summaries = []
                        for img_res in obs_list:
                            req_key = img_res.get('media_key')
                            if req_key is not None:
                                if req_key not in by_key:
                                    raise gc.GeminiClientError('GROUNDING_MEDIA_MISMATCH', f'Unknown media_key {req_key}')
                                m = by_key[req_key]
                                pos = m['position']
                            else:
                                pos = img_res.get('position')
                                if pos not in by_pos:
                                    raise gc.GeminiClientError('GROUNDING_MEDIA_MISMATCH', f'Unknown position {pos}')
                                m = by_pos[pos]
                            val = gc.validate_media_image_result(img_res, m['note_id'], pos, m['sha256'])
                            summaries.append(f'{m["media_key"]}: {val["observation"][:120]}')
                            aliases.extend(val.get('discovered_aliases') or [])
                            findings.append({
                                'at': legacy.now(), 'task_id': tid, 'stage': 'images',
                                'note_id': m['note_id'], 'media_key': m['media_key'],
                                'position': pos, 'sha256': m['sha256'],
                                'reviewer': 'gemini', 'model': entry.get('model') or model_label,
                                'readable': val['readable'], 'observation': val['observation'],
                                'ocr_key_quotes': val['ocr_key_quotes'],
                            })
                            if val['readable'] and not val['blank_or_unloaded']:
                                media_keys.append(m['media_key'])
                                positions.append(m['media_key'])
                            else:
                                gaps.append(f'{m["media_key"]}:unreadable_or_blank')
                        summary = '; '.join(summaries)
                        if not any(k.startswith('comment:') for k in media_keys):
                            gaps.append('comment_attachments_and_video_separate')
                        else:
                            gaps.append('video_separate')
                    else:
                        raise gc.GeminiClientError('UNSUPPORTED_STAGE', stage)

                    receipt = _build_receipt(db, project, task, packet, summary=summary,
                                             model=entry.get('model') or model_label,
                                             gaps=gaps, positions=positions, media_reviewed_keys=media_keys)
                    if stage == 'images' and media_items:
                        receipt['source_file'] = media_items[0]['file']
                    rdir = _gemini_dir(project) / 'receipts'
                    rdir.mkdir(parents=True, exist_ok=True, mode=0o700)
                    rpath = rdir / f'{tid}-{pid[:16]}-hybrid-{uuid.uuid4().hex[:8]}.json'
                    legacy.write_json(rpath, receipt)
                    res = bridge.review(db, tid, rpath)
                    for rec in findings:
                        _append_jsonl(_gemini_dir(project) / 'findings.jsonl', rec)
                    _update_discoveries(project, task_id=tid, stage=stage,
                                        source_hashes=receipt['bridge_snapshot_hashes'],
                                        aliases=aliases, queries=queries, authors=authors)
                    enq = _enqueue_downstream(db, project, stage=stage, task=task,
                                              triage_cards=cards, triage_result=triage_res,
                                              body_result=body_res, round_id=round_id,
                                              auto_enqueue=auto_enqueue)
                    committed_items.append({'task_id': tid, 'event_id': res['event_id'],
                                            'status': res['status'], 'enqueued_tasks': enq})
                finally:
                    db.close()
        except Exception as exc:
            errors.append({'task_id': tid, 'code': getattr(exc, 'code', type(exc).__name__),
                           'detail': gc.sanitize_error_text(str(exc))})
    return {'committed': len(committed_items), 'errors': errors, 'items': committed_items}


def pipeline_status(project: Path, *, round_id: str | None = None) -> dict:
    project = Path(project).resolve()
    db = native.open_lookup_project(project)
    try:
        stop = db.get_meta('stop')
        summary = bridge.summary(db)
        stages: dict[str, dict] = {}
        allowed = set(rounds.task_ids(db, round_id)) if round_id else None
        for row in db.db.execute("SELECT id, status, payload FROM tasks WHERE kind='native'"):
            if allowed is not None and row['id'] not in allowed:
                continue
            p = json.loads(row['payload'])
            st = p.get('stage', 'unknown')
            bucket = stages.setdefault(st, {'total': 0, 'complete': 0, 'pending': 0, 'held': 0, 'awaiting_review': 0})
            bucket['total'] += 1
            if row['status'] == 'complete':
                bucket['complete'] += 1
            else:
                bucket['pending'] += 1
            br = p.get('bridge') or {}
            if (br.get('fault') or {}).get('hold'):
                bucket['held'] += 1
            if br.get('awaiting_review'):
                bucket['awaiting_review'] += 1
    finally:
        db.close()
    gdir = project / 'gemini'
    findings_file = gdir / 'findings.jsonl'
    if findings_file.is_file():
        with findings_file.open(encoding='utf-8') as stream:
            findings_count = sum(1 for _ in stream)
    else:
        findings_count = 0
    discoveries = legacy.read_json(gdir / 'discoveries.json', {'aliases': {}, 'queries': {}, 'authors': {}})
    return {
        'project': str(project),
        'project_stop': stop,
        'stages': stages,
        'bridge_summary': summary,
        'findings_count': findings_count,
        'discovered_counts': {k: len(discoveries.get(k) or {}) for k in ('aliases', 'queries', 'authors')},
        'no_platform_recall_estimate': True,
    }


def doctor(project: Path, binding_name: str | None = None, *, config: gc.GeminiConfig | None = None) -> dict:
    project = Path(project).resolve()
    cfg = config or gc.GeminiConfig.from_env()
    st = pipeline_status(project)
    binding_info = None
    shared_stops = []
    if binding_name:
        b = bridge.load_binding(project, binding_name)
        binding_info = {
            'binding_name': binding_name,
            'state': b.get('state'),
            'background_text_collection': b.get('background_text_collection') is True,
            'manual_single_tab': b.get('manual_single_tab') is True,
            'context_id': b.get('context_id'),
        }
        keys = identity.related_keys(b.get('profile_guard_key'), b.get('account_uid'))
        for k in keys:
            sp = identity.guard_directory(k) / 'STOP.json'
            if sp.is_file():
                shared_stops.append({'guard_key_prefix': k[:12], 'reason': legacy.read_json(sp, {}).get('reason')})
    recommended_mode = 'api-async' if cfg.api_key else 'agent-hybrid'
    return {
        'ok': True,
        'recommended_mode': recommended_mode,
        'gemini': cfg.public_summary(),
        'binding': binding_info,
        'shared_account_stops': shared_stops,
        'status': st,
    }


def synthesize(project: Path, research_goal: str, output_path: Path, *,
               client: gc.GeminiClient | None = None, offline_markdown: bool = False,
               round_id: str | None = None) -> dict:
    project = Path(project).resolve()
    out = Path(output_path)
    st = pipeline_status(project, round_id=round_id)
    findings_file = project / 'gemini' / 'findings.jsonl'
    findings = [json.loads(line) for line in findings_file.read_text(encoding='utf-8').splitlines() if line.strip()] if findings_file.is_file() else []
    discoveries = legacy.read_json(project / 'gemini' / 'discoveries.json', {'aliases': {}, 'queries': {}, 'authors': {}})
    bundle = {
        'research_goal': research_goal,
        'status': st,
        'findings': findings,
        'discoveries': discoveries,
    }
    appendix_lines = [
        '\n---\n',
        '## 覆盖范围与未完成缺口台账（程序核对）\n',
        '> 本报告仅覆盖已发现且实际审读的公开内容，不构成全站召回率或“无负面评价”断言。\n',
        '| 阶段 | 总任务 | 已完成 | 待处理 | 阻塞/缺口 | 待审读 |',
        '| --- | ---: | ---: | ---: | ---: | ---: |',
    ]
    for stage, b in sorted((st.get('stages') or {}).items()):
        appendix_lines.append(f'| {stage} | {b["total"]} | {b["complete"]} | {b["pending"]} | {b["held"]} | {b["awaiting_review"]} |')
    appendix = '\n'.join(appendix_lines) + '\n'

    if offline_markdown or (client is None and not os.environ.get('GEMINI_API_KEY')):
        lines = [f'# 小红书深度检索综合报告（离线汇编）\n', f'- 研究目标：{research_goal}',
                 f'- 已提取落地证据数：{len(findings)}\n', '## 分级证据摘录\n']
        for idx, f in enumerate(findings, 1):
            lines.append(f'{idx}. **[{f.get("attribution", f.get("stage", "obs"))}]** '
                         f'note `{f.get("note_id", "")}`：{f.get("experience_summary") or f.get("observation", "")}')
            if f.get('quote'):
                lines.append(f'   - 原文摘录：「{f["quote"]}」')
            if f.get('missing_confirmation'):
                lines.append(f'   - 待补确认：{f["missing_confirmation"]}')
        md = '\n'.join(lines) + appendix
        model = 'offline-deterministic'
    else:
        cli = client or gc.GeminiClient()
        res = cli.synthesize_report(research_goal, bundle)
        md = res['markdown'].rstrip() + appendix
        model = res['model']

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding='utf-8')
    return {'output': str(out), 'model': model, 'findings_count': len(findings),
            'sha256': hashlib.sha256(out.read_bytes()).hexdigest()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path)
    sub = parser.add_subparsers(dest='command', required=True)

    d = sub.add_parser('doctor')
    d.add_argument('--binding')

    s = sub.add_parser('status')
    s.add_argument('--round', dest='round_id')

    r = sub.add_parser('run')
    r.add_argument('--binding', required=True)
    r.add_argument('--mode', choices=('api-async', 'collect-only', 'review-only'), default='api-async')
    r.add_argument('--research-goal', default='')
    r.add_argument('--units', type=int, default=40)
    r.add_argument('--max-seconds', type=int, default=1800)
    r.add_argument('--interval', type=float, default=5.0)
    r.add_argument('--jitter', type=float, default=1.2)
    r.add_argument('--review-workers', type=int, default=4)
    r.add_argument('--max-review-backlog', type=int, default=20)
    r.add_argument('--round', dest='round_id')
    r.add_argument('--auto-enqueue', action=argparse.BooleanOptionalAction, default=True)
    r.add_argument('--auto-expand-queries', action='store_true')
    r.add_argument('--max-expanded-queries', type=int, default=0)
    r.add_argument('--include-media', action='store_true')
    r.add_argument('--stages', help='Optional comma-separated stage filter (e.g. search or body,roots)')
    r.add_argument('--task-list', type=Path, help='Optional JSON file of explicit task IDs to collect')
    r.add_argument('--search-round-robin', action='store_true',
                   help='Rotate fairly across ready search queries instead of exhausting one query first')
    r.add_argument('--max-pages-per-search', type=int, default=None,
                   help='Cap pages collected per search task in this run')
    r.add_argument('--max-pages-per-thread', type=int, default=None,
                   help='Cap pages collected per comment thread (roots/replies) task in this run')
    r.add_argument('--allow-unsettled-page1', action='store_true',
                   help='Allow page-1 default-sort search card extraction when background masonry layout is unsettled.')
    r.add_argument('--cooldown-every', type=int, default=12,
                   help='Insert a polite cooldown after every N collected units (0 disables).')
    r.add_argument('--cooldown-seconds', type=float, default=18.0,
                   help='Base cooldown duration in seconds when --cooldown-every triggers.')
    r.add_argument('--auto-attach-sources', action=argparse.BooleanOptionalAction, default=True,
                   help='Automatically attach already-captured observed URLs to pending tasks missing one.')
    r.add_argument('--auto-recheck', action=argparse.BooleanOptionalAction, default=True,
                   help='Automatically run read-only same-page recheck+attest once on MANUAL_VALIDATOR_CHANGED.')
    r.add_argument('--fallback-bindings', default='',
                   help='Comma-separated ready binding names on distinct Chrome/XHS accounts to fail over to on access stop.')
    r.add_argument('--fast-model')
    r.add_argument('--deep-model')
    r.add_argument('--vision-model')
    r.add_argument('--api-base')

    ex = sub.add_parser('export-review-batch')
    ex.add_argument('--output', required=True, type=Path)
    ex.add_argument('--limit', type=int, default=8)
    ex.add_argument('--round', dest='round_id')
    ex.add_argument('--task-list', type=Path, help='Optional JSON file of explicit task IDs to export')
    ex.add_argument('--stages', help='Optional comma-separated stage filter (e.g. search,body,roots)')
    ex.add_argument('--include-media', action=argparse.BooleanOptionalAction, default=True)
    ex.add_argument('--overwrite', action='store_true', help='Overwrite existing output JSON file if present.')

    mp = sub.add_parser('mine-unnamed-pool')
    mp.add_argument('--config', required=True, type=Path)
    mp.add_argument('--raw-dirs', nargs='+', type=Path,
                    help='Snapshot directories to scan (defaults to <project>/bridge/raw)')
    mp.add_argument('--out-pool', required=True, type=Path)
    mp.add_argument('--out-manifest', type=Path)
    mp.add_argument('--top-n', type=int, default=15)
    mp.add_argument('--ip-priority', default='')
    mp.add_argument('--tiers', default='Tier-S')

    rp = sub.add_parser('repair-observed-urls')
    rp.add_argument('--task-list', type=Path, help='Optional JSON file restricting task IDs to repair')

    cm = sub.add_parser('commit-review-batch')
    cm.add_argument('--file', required=True, type=Path)
    cm.add_argument('--round', dest='round_id')
    cm.add_argument('--auto-enqueue', action=argparse.BooleanOptionalAction, default=True)

    rv = sub.add_parser('render-review-batch')
    rv.add_argument('--input', required=True, type=Path)
    rv.add_argument('--output', type=Path)
    rv.add_argument('--overwrite', action='store_true', help='Overwrite existing output Markdown file if present.')

    ck = sub.add_parser('check-manifest')
    ck.add_argument('--manifest', required=True, type=Path)

    sy = sub.add_parser('synthesize')
    sy.add_argument('--research-goal', required=True)
    sy.add_argument('--output', required=True, type=Path)
    sy.add_argument('--round', dest='round_id')
    sy.add_argument('--offline-markdown', action='store_true')
    sy.add_argument('--deep-model')
    sy.add_argument('--api-base')

    args = parser.parse_args()
    if args.command != 'render-review-batch' and not args.project:
        parser.error(f'--project is required for {args.command}')
    if args.command == 'doctor':
        result = doctor(args.project, args.binding)
    elif args.command == 'status':
        result = pipeline_status(args.project, round_id=args.round_id)
    elif args.command == 'repair-observed-urls':
        explicit_ids = None
        if args.task_list:
            from xhs_batch import parse_task_ids
            explicit_ids = parse_task_ids(args.task_list)
        result = auto_attach_observed_sources(args.project, task_ids=explicit_ids)
    elif args.command == 'export-review-batch':
        export_ids = None
        if args.task_list:
            from xhs_batch import parse_task_ids
            export_ids = set(parse_task_ids(args.task_list))
        export_stages = {s.strip() for s in args.stages.split(',') if s.strip()} if args.stages else None
        result = export_review_batch(args.project, args.output, limit=args.limit,
                                     round_id=args.round_id, include_media=args.include_media,
                                     overwrite=args.overwrite, task_ids=export_ids, stages=export_stages)
    elif args.command == 'mine-unnamed-pool':
        import xhs_unnamed_pool as unnamed_pool
        raw_dirs = args.raw_dirs or [Path(args.project).resolve() / 'bridge' / 'raw']
        ip_prio = [x.strip() for x in args.ip_priority.split(',') if x.strip()] if args.ip_priority else None
        tiers = tuple(x.strip() for x in args.tiers.split(',') if x.strip()) or ('Tier-S',)
        result = unnamed_pool.mine_unnamed_pool(
            config_path=args.config,
            raw_dirs=raw_dirs,
            out_pool=args.out_pool,
            out_manifest=args.out_manifest,
            top_n=args.top_n,
            ip_priority=ip_prio,
            tiers_for_manifest=tiers,
        )
    elif args.command == 'commit-review-batch':
        result = commit_review_batch(args.project, args.file, auto_enqueue=args.auto_enqueue,
                                     round_id=args.round_id)
    elif args.command == 'render-review-batch':
        result = render_review_batch(args.input, args.output, overwrite=args.overwrite)
    elif args.command == 'check-manifest':
        result = check_manifest(args.project, args.manifest)
    elif args.command == 'synthesize':
        cli = None if args.offline_markdown else gc.GeminiClient(
            gc.GeminiConfig.from_env(deep_model=args.deep_model, api_base=args.api_base))
        result = synthesize(args.project, args.research_goal, args.output,
                            client=cli, offline_markdown=args.offline_markdown, round_id=args.round_id)
    else:
        cli = None
        if args.mode in {'api-async', 'review-only'}:
            cli = gc.GeminiClient(gc.GeminiConfig.from_env(
                fast_model=args.fast_model, deep_model=args.deep_model,
                vision_model=args.vision_model, api_base=args.api_base))
        stage_filter = None
        if args.stages:
            stage_filter = {s.strip() for s in args.stages.split(',') if s.strip()}
            invalid = stage_filter - set(bridge.STAGES)
            if invalid:
                raise legacy.ResearchError(f'Invalid --stages values: {sorted(invalid)}')
        explicit_ids = None
        if args.task_list:
            from xhs_batch import parse_task_ids
            explicit_ids = parse_task_ids(args.task_list)
        fallback_list = [s.strip() for s in args.fallback_bindings.split(',') if s.strip()] if args.fallback_bindings else None
        result = run_pipeline(
            args.project, args.binding, research_goal=args.research_goal, mode=args.mode,
            units=args.units, max_seconds=args.max_seconds, interval=args.interval, jitter=args.jitter,
            review_workers=args.review_workers, max_review_backlog=args.max_review_backlog,
            round_id=args.round_id, auto_enqueue=args.auto_enqueue,
            auto_expand_queries=args.auto_expand_queries, max_expanded_queries=args.max_expanded_queries,
            include_media=args.include_media, stages=stage_filter, task_ids=explicit_ids,
            search_round_robin=args.search_round_robin, max_pages_per_search=args.max_pages_per_search,
            max_pages_per_thread=args.max_pages_per_thread,
            allow_unsettled_page1=args.allow_unsettled_page1,
            cooldown_every=args.cooldown_every, cooldown_seconds=args.cooldown_seconds,
            auto_attach_sources=args.auto_attach_sources, auto_recheck=args.auto_recheck,
            fallback_bindings=fallback_list,
            client=cli,
            emit=lambda ev: print(json.dumps(ev, ensure_ascii=False), flush=True),
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (legacy.ResearchError, gc.GeminiClientError, ValueError, OSError) as exc:
        print(json.dumps({'ok': False, 'code': getattr(exc, 'code', type(exc).__name__),
                          'reason': gc.sanitize_error_text(str(exc))}, ensure_ascii=False))
        raise SystemExit(1)
