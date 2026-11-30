"""Cross-project browser turns and persistent target ownership. No browser I/O."""
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import os
from pathlib import Path
import time
import uuid

import xhs_account_identity as identity
import xhs_research as legacy
from xhs_queue import QueueCheckpoint, ensure_project_active, queue_guard

_TICKET_FDS = set()


def _after_fork():
    for fd in _TICKET_FDS:
        os.close(fd)
    _TICKET_FDS.clear()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_after_fork)


class TargetOwned(legacy.ResearchError):
    code = 'TARGET_OWNED_BY_OTHER_PROJECT'


def claim_targets(project, binding):
    """Same-project recovery may reuse a tab; another project may never adopt it."""
    project = str(Path(project).resolve())
    context = binding.get('context_id')
    targets = [slot.get('page') for slot in binding.get('tabs', {}).values()
               if slot.get('page') and not slot.get('released')]
    if not context or not targets:
        return
    root = legacy.account_root()
    file = root / 'browser-target-owners.json'
    if file.is_symlink():
        raise legacy.ResearchError('Unsafe browser target registry')
    with identity.lock_file(root / 'browser-target-owners.lock', wait_seconds=1.0):
        owners = legacy.read_json(file, {})
        ids = [hashlib.sha256((context + '\0' + page.lower()).encode()).hexdigest()
               for page in targets]
        for key in ids:
            if key in owners and owners[key] != project:
                raise TargetOwned('Create an independent binding; this browser target belongs to another project')
        changed = any(key not in owners for key in ids)
        owners.update({key: project for key in ids})
        if changed:
            legacy.write_json(file, owners)


@contextmanager
def browser_turn(project, binding, acquire, deadline, checkpoint, emit=None,
                 clock=time.monotonic, sleep=time.sleep, check=None):
    """FIFO per overlapping account group; hold a lease only for one browser unit.

    Tickets are kernel-locked, so killed processes cannot block future work.
    A global ticket sequence orders arrivals, but unrelated accounts skip them.
    Existing API collectors still exclude these turns via the shared account lock.
    """
    root = legacy.account_root() / 'browser-queue'
    if root.is_symlink():
        raise legacy.ResearchError('Unsafe browser queue')
    root.mkdir(mode=0o700, exist_ok=True)
    profile, uid = binding['profile_guard_key'], binding['account_uid']
    ticket = None
    fd = None
    owner_pid = os.getpid()
    started = clock()
    last_notice = None
    check = check or (lambda: ensure_project_active(project))
    try:
        with queue_guard(root):
            sequence = legacy.read_json(root / 'sequence.json', {}).get('last', 0)
            if type(sequence) is not int or sequence < 0:
                raise legacy.ResearchError('Invalid browser queue sequence')
            legacy.write_json(root / 'sequence.json', {'last': sequence + 1})
            ticket = root / (str(sequence + 1).zfill(24) + '-' + uuid.uuid4().hex + '.ticket')
            fd = os.open(ticket, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            _TICKET_FDS.add(fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            # Credential-free guard keys only. No search terms or account UID.
            os.write(fd, legacy.json.dumps({'profile': profile, 'uid_key': identity.uid_key(uid)}).encode())
        while True:
            if Path(checkpoint).exists():
                raise QueueCheckpoint('requested')
            if clock() >= deadline:
                raise QueueCheckpoint('time_budget')
            stack = None
            try:
                check()
                keys = set(identity.related_keys(profile, uid))
                with queue_guard(root):
                    ahead = False
                    for other in sorted(root.glob('*.ticket')):
                        if other == ticket:
                            break
                        other_fd = os.open(other, os.O_RDWR | os.O_NOFOLLOW)
                        try:
                            try:
                                fcntl.flock(other_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                entry = legacy.read_json(other)
                                if keys.intersection((entry['profile'], entry['uid_key'])):
                                    ahead = True
                                    break
                            else:
                                other.unlink()
                        finally:
                            os.close(other_fd)
                if not ahead:
                    stack = ExitStack()
                    try:
                        acquired = stack.enter_context(acquire())
                        check()
                        if Path(checkpoint).exists(): raise QueueCheckpoint('requested')
                        if clock() >= deadline: raise QueueCheckpoint('time_budget')
                    except BaseException:
                        stack.close()
                        raise
            except legacy.CollectionBusy:
                stack = None
            if stack is not None:
                with stack:
                    # Exceptions from collection escape without replaying a unit.
                    yield acquired
                return
            if emit and (last_notice is None or clock() - last_notice >= 10):
                emit({'event': 'waiting', 'reason': 'shared_account_queue',
                      'wait_seconds': round(clock() - started, 2),
                      'actor': 'runner', 'requires_user_input': False})
                last_notice = clock()
            sleep(max(0, min(.25, deadline - clock())))
    finally:
        if ticket is not None and os.getpid() == owner_pid:
            with queue_guard(root):
                ticket.unlink(missing_ok=True)
                if fd is not None:
                    _TICKET_FDS.discard(fd)
                    os.close(fd)
