"""Real process/thread lock tests; synthetic accounts, no browser or network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import xhs_account_identity as identity
import xhs_research as legacy

UID = '1' * 24
A, B = 'a' * 64, 'b' * 64
PROBE = '''
import sys
from pathlib import Path
import xhs_account_identity as identity
identity.legacy.account_root = lambda: Path(sys.argv[1])
try:
    with identity.account_lease(sys.argv[2], sys.argv[3] or None):
        print('acquired', flush=True)
        if sys.argv[4] == 'hold': sys.stdin.readline()
except identity.legacy.CollectionBusy:
    print('busy', flush=True)
except identity.legacy.StopRun:
    print('stopped', flush=True)
'''


class ConcurrentAccounts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.patch = patch.object(legacy, 'account_root', return_value=self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def process(self, key, uid='', hold=False):
        return subprocess.Popen(
            [sys.executable, '-B', '-c', PROBE, str(self.root), key, uid,
             'hold' if hold else 'try'], cwd=Path(__file__).parent,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True)

    def probe(self, key, uid=''):
        process = self.process(key, uid)
        out, err = process.communicate(timeout=8)
        self.assertEqual(process.returncode, 0, err)
        return out.strip()

    @contextmanager
    def holder(self, key=A, uid=''):
        process = self.process(key, uid, hold=True)
        try:
            import select
            ready, _, _ = select.select([process.stdout], [], [], 8)
            self.assertTrue(ready, 'holder did not start')
            self.assertEqual(process.stdout.readline().strip(), 'acquired')
            yield process
        finally:
            process.communicate('\n', timeout=8)

    def test_unrelated_accounts_can_collect_at_once(self):
        with self.holder():
            self.assertEqual(self.probe(B), 'acquired')
            self.assertEqual(self.probe(A), 'busy')

    def test_same_uid_profiles_remain_serial(self):
        identity.associate(UID, A)
        identity.associate(UID, B)
        with self.holder(A, UID):
            self.assertEqual(self.probe(B, UID), 'busy')
        self.assertEqual(self.probe(B, UID), 'acquired')

    def test_same_thread_reentrant_but_other_thread_is_not(self):
        def attempt():
            try:
                with identity.account_lease(A): return 'acquired'
            except legacy.CollectionBusy: return 'busy'
        with identity.account_lease(A):
            with identity.account_lease(A):
                with ThreadPoolExecutor(max_workers=1) as pool:
                    self.assertEqual(pool.submit(attempt).result(timeout=8), 'busy')
        self.assertEqual(attempt(), 'acquired')

    @unittest.skipUnless(hasattr(os, 'fork'), 'requires fork')
    def test_fork_does_not_inherit_reentrancy(self):
        with identity.account_lease(A):
            pid = os.fork()
            if pid == 0:
                try:
                    with identity.account_lease(A): os._exit(9)
                except legacy.CollectionBusy: os._exit(0)
                except BaseException: os._exit(8)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)

    def test_association_cannot_merge_an_active_account(self):
        identity.associate(UID, A)
        with self.holder(B):
            with self.assertRaises(legacy.CollectionBusy): identity.associate(UID, B)
        self.assertNotIn(B, identity.related_keys(A, UID))
        identity.associate(UID, B)
        self.assertIn(B, identity.related_keys(A, UID))

    def test_existing_association_does_not_need_collection_lock(self):
        identity.associate(UID, A)
        with self.holder(A, UID):
            self.assertEqual(identity.associate(UID, A), identity.uid_key(UID))

    def test_stop_is_shared_by_aliases_not_unrelated_accounts(self):
        identity.associate(UID, A)
        identity.associate(UID, B)
        with self.assertRaises(legacy.StopRun):
            identity.stop_all(identity.related_keys(A, UID), 'synthetic stop')
        self.assertEqual(self.probe(B), 'stopped')
        self.assertEqual(self.probe('c' * 64), 'acquired')

    def test_crashed_process_releases_lock(self):
        with self.holder() as process:
            process.kill()
            process.wait(timeout=8)
        self.assertEqual(self.probe(A), 'acquired')

    def test_recovery_does_not_hold_global_registry(self):
        from xhs_note_recovery import locked_stops
        with locked_stops(A, UID):
            self.assertEqual(self.probe(B), 'acquired')
            self.assertEqual(self.probe(A), 'busy')

    def test_partial_acquisition_failure_releases_all_new_locks(self):
        identity.associate(UID, A)
        identity.associate(UID, B)
        with identity.lock_file(identity.guard_directory(B) / 'collection.lock'):
            with self.assertRaises(legacy.CollectionBusy):
                with identity.account_lease(A, UID): pass
            with identity.lock_file(identity.guard_directory(A) / 'collection.lock'): pass
        self.assertEqual(legacy._ACCOUNT_LOCKS, {})

    def test_legacy_and_bridge_share_thread_owned_lock(self):
        run = self.root / 'run'
        legacy.write_json(run / 'run.json', {'closed': False})
        legacy.write_json(run / 'account.json', {'key': A})
        with legacy.account_lock(run):
            with identity.account_lease(A):
                self.assertEqual(self.probe(A), 'busy')
        with identity.account_lease(A):
            with legacy.account_lock(run):
                self.assertEqual(self.probe(A), 'busy')
        self.assertEqual(legacy._ACCOUNT_LOCKS, {})


if __name__ == '__main__':
    unittest.main()
