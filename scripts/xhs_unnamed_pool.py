#!/usr/bin/env python3
"""Generic config-driven miner for unnamed-entity experiencer accounts in XHS snapshots.

Scans historical raw JSON comment snapshots (bridge/raw/*.json or snapshot dirs),
identifies commenter UIDs whose public comments indicate first-hand target-topic
experience without naming any target entity in that thread, performs zero-cost
cross-thread resolution using the same UID's other captured comments, and optionally
emits a ready-to-import native manifest (`stage: author`) for polite profile lookup.

All domain terms, tier rules, and entity names live in caller-supplied config JSON;
no private project paths, hospital names, or user credentials belong in this module.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import Iterable

HEX_24_RE = re.compile(r'([a-f0-9]{24})')
PROFILE_UID_RE = re.compile(r'/user/profile/([a-f0-9]{24})')


def _extract_note_id(raw: dict) -> str:
    for key in ('note_id', 'target'):
        val = str(raw.get(key) or '').strip()
        if re.fullmatch(r'[a-f0-9]{24}', val):
            return val
    for ukey in ('url', 'pageUrl'):
        url = str(raw.get(ukey) or '')
        m = re.search(r'/(?:explore|search_result|discovery/item)/([a-f0-9]{24})', url)
        if m:
            return m.group(1)
    return ''


def _extract_comment_uid(item: dict) -> str:
    for key in ('author_uid', 'user_id', 'uid'):
        val = str(item.get(key) or '').strip()
        if re.fullmatch(r'[a-f0-9]{24}', val):
            return val
    href = str(item.get('authorHrefRaw') or item.get('author_url') or '')
    m = PROFILE_UID_RE.search(href)
    return m.group(1) if m else ''


def _iter_snapshot_files(raw_dirs: Iterable[Path]) -> list[Path]:
    seen: set[Path] = set()
    files: list[Path] = []
    for base in raw_dirs:
        p = Path(base).resolve()
        cand_dir = p / 'bridge' / 'raw' if (p / 'bridge' / 'raw').is_dir() else p
        if not cand_dir.is_dir():
            continue
        for fp in sorted(cand_dir.glob('*.json')):
            if fp.name.endswith('-receipt.json') or fp.is_symlink():
                continue
            if fp not in seen:
                seen.add(fp)
                files.append(fp)
    return files


def _compile_patterns(items: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(pat, re.I) for pat in items if isinstance(pat, str) and pat.strip()]


def _extract_ip_hint(time_str: str, ip_loc: str) -> str:
    if ip_loc and ip_loc.strip():
        return ip_loc.strip()
    m = re.search(r'(?:\d{2}:\d{2}|\d{2}-\d{2}|昨天|今天|刚刚|前)([^\d\s]{2,6})$', str(time_str or '').strip())
    return m.group(1) if m else ''


def mine_unnamed_pool(
    *,
    config_path: Path,
    raw_dirs: list[Path],
    out_pool: Path,
    out_manifest: Path | None = None,
    top_n: int = 15,
    ip_priority: list[str] | None = None,
    tiers_for_manifest: tuple[str, ...] = ('Tier-S',),
) -> dict:
    """Mine unnamed experiencer commenter UIDs and optionally emit a `stage: author` manifest."""
    cfg = json.loads(Path(config_path).read_text(encoding='utf-8'))
    context_pats = _compile_patterns(cfg.get('context_patterns') or [])
    tier_specs = cfg.get('tier_rules') or []
    compiled_tiers = [
        (
            str(spec.get('name') or 'Tier-C'),
            _compile_patterns(spec.get('patterns') or []),
            bool(spec.get('require_context', True)),
        )
        for spec in tier_specs
    ]
    named_entities = [str(x).strip() for x in (cfg.get('named_entities') or []) if str(x).strip()]
    exclude_author_pats = [str(x) for x in (cfg.get('exclude_author_patterns') or []) if str(x).strip()]
    scope_label = str(cfg.get('scope_label') or 'Unnamed experiencer pool')
    ip_prio_list = [x.strip() for x in (ip_priority or cfg.get('ip_priority') or []) if x.strip()]
    ip_rank_map = {ip: idx for idx, ip in enumerate(ip_prio_list)}

    files = _iter_snapshot_files(raw_dirs)
    uid_all_comments: dict[str, list[dict]] = {}
    uid_context_hits: dict[str, list[dict]] = {}

    for fp in files:
        try:
            raw = json.loads(fp.read_text(encoding='utf-8'))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(raw, dict):
            continue
        cmts = raw.get('results') or raw.get('comments') or []
        if not isinstance(cmts, list) or not cmts:
            continue
        note_id = _extract_note_id(raw)
        note_title = str(raw.get('title') or (raw.get('note') or {}).get('title') or '')
        note_url = str(raw.get('url') or raw.get('pageUrl') or '')
        if not note_url and note_id:
            note_url = f'https://www.xiaohongshu.com/explore/{note_id}'
        note_ctx_match = any(p.search(note_title) for p in context_pats) if context_pats else True
        sha = hashlib.sha256(fp.read_bytes()).hexdigest()

        for c in cmts:
            if not isinstance(c, dict):
                continue
            uid = _extract_comment_uid(c)
            text = str(c.get('text') or '').strip()
            if not uid or not text:
                continue
            rec = {
                'uid': uid,
                'author': str(c.get('author') or '').strip(),
                'ip_hint': _extract_ip_hint(str(c.get('time') or ''), str(c.get('ip_location') or '')),
                'time': str(c.get('time') or '').strip(),
                'note_id': note_id,
                'note_title': note_title,
                'comment_id': str(c.get('commentId') or c.get('id') or '').strip(),
                'url': note_url,
                'text': text,
                'raw_file': str(fp),
                'raw_sha256': sha,
            }
            uid_all_comments.setdefault(uid, []).append(rec)

            has_ctx = note_ctx_match or any(p.search(text) for p in context_pats)
            matched_tier = ''
            for tname, tpats, req_ctx in compiled_tiers:
                if req_ctx and not has_ctx:
                    continue
                if any(p.search(text) for p in tpats):
                    matched_tier = tname
                    break
            if matched_tier and not any(ent in text for ent in named_entities):
                rec['matched_tier'] = matched_tier
                uid_context_hits.setdefault(uid, []).append(rec)

    tier_order = {spec_name: idx for idx, (spec_name, _, _) in enumerate(compiled_tiers)}
    accounts: list[dict] = []
    tier_counts: dict[str, int] = {spec_name: 0 for spec_name, _, _ in compiled_tiers}
    resolved_count = 0

    for uid, hits in uid_context_hits.items():
        all_for_uid = uid_all_comments.get(uid) or hits
        resolved_docs = sorted({
            ent
            for c in all_for_uid
            for ent in named_entities
            if ent in c['text']
        })
        if resolved_docs:
            resolved_count += 1
        hits_sorted = sorted(
            hits,
            key=lambda h: (tier_order.get(h['matched_tier'], 99), -len(h['text'])),
        )
        best = hits_sorted[0]
        tier = best['matched_tier']
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
        ip_hint = best['ip_hint'] or next((c['ip_hint'] for c in all_for_uid if c['ip_hint']), '')
        accounts.append({
            'uid': uid,
            'author': best['author'] or next((c['author'] for c in all_for_uid if c['author']), ''),
            'ip_hint': ip_hint,
            'tier': tier,
            'cross_thread_resolved_doctors': resolved_docs,
            'reverse_lookup_status': 'resolved_cross_thread' if resolved_docs else 'pending_profile_lookup',
            'trigger_comment': {
                'note_id': best['note_id'],
                'note_title': best['note_title'],
                'comment_id': best['comment_id'],
                'time': best['time'],
                'url': best['url'],
                'text': best['text'],
                'raw_file': best['raw_file'],
                'raw_sha256': best['raw_sha256'],
            },
            'total_comments_seen': len(all_for_uid),
            'profile_url': f'https://www.xiaohongshu.com/user/profile/{uid}',
        })

    accounts.sort(
        key=lambda a: (
            tier_order.get(a['tier'], 99),
            0 if a['cross_thread_resolved_doctors'] else 1,
            -a['total_comments_seen'],
            a['uid'],
        )
    )

    pool_payload = {
        'scope': scope_label,
        'files_scanned': len(files),
        'unique_commenter_uids_scanned': len(uid_all_comments),
        'pool_count': len(accounts),
        'tier_counts': tier_counts,
        'cross_thread_zero_cost_resolved_count': resolved_count,
        'accounts': accounts,
    }
    Path(out_pool).parent.mkdir(parents=True, exist_ok=True)
    Path(out_pool).write_text(json.dumps(pool_payload, ensure_ascii=False, indent=2), encoding='utf-8')

    manifest_units: list[dict] = []
    if out_manifest is not None:
        tier_allow = set(tiers_for_manifest)
        candidates = [
            a for a in accounts
            if a['reverse_lookup_status'] == 'pending_profile_lookup'
            and a['tier'] in tier_allow
            and not any(pat in (a.get('author') or '') for pat in exclude_author_pats)
        ]
        candidates.sort(
            key=lambda a: (
                tier_order.get(a['tier'], 99),
                ip_rank_map.get(a.get('ip_hint') or '', len(ip_rank_map) + 1),
                -int(a.get('total_comments_seen') or 1),
                -len((a.get('trigger_comment') or {}).get('text') or ''),
                a['uid'],
            )
        )
        for rank, a in enumerate(candidates[:max(0, int(top_n))], 1):
            tc = a['trigger_comment']
            src = tc.get('raw_file') or ''
            manifest_units.append({
                'stage': 'author',
                'target': a['uid'],
                'url': a['profile_url'],
                'priority': 88,
                'next': f'Reverse lookup #{rank} ({a["tier"]}/{a.get("ip_hint") or "?"}) from note {tc.get("note_id")}',
                'sources': [src] if src else [],
            })
        Path(out_manifest).parent.mkdir(parents=True, exist_ok=True)
        Path(out_manifest).write_text(
            json.dumps({'units': manifest_units}, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

    return {
        'ok': True,
        'files_scanned': len(files),
        'unique_uids_scanned': len(uid_all_comments),
        'pool_count': len(accounts),
        'tier_counts': tier_counts,
        'cross_thread_zero_cost_resolved_count': resolved_count,
        'out_pool': str(Path(out_pool)),
        'manifest_units': len(manifest_units),
        'out_manifest': str(Path(out_manifest)) if out_manifest else '',
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--raw-dirs', required=True, nargs='+', type=Path)
    parser.add_argument('--out-pool', required=True, type=Path)
    parser.add_argument('--out-manifest', type=Path)
    parser.add_argument('--top-n', type=int, default=15)
    parser.add_argument('--ip-priority', default='')
    parser.add_argument('--tiers', default='Tier-S')
    args = parser.parse_args()

    res = mine_unnamed_pool(
        config_path=args.config,
        raw_dirs=args.raw_dirs,
        out_pool=args.out_pool,
        out_manifest=args.out_manifest,
        top_n=args.top_n,
        ip_priority=[x.strip() for x in args.ip_priority.split(',') if x.strip()] if args.ip_priority else None,
        tiers_for_manifest=tuple(x.strip() for x in args.tiers.split(',') if x.strip()) or ('Tier-S',),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
