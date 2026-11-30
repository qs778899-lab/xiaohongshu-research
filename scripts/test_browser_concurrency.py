"""Independent process tests for browser FIFO, cancellation and target ownership."""
from contextlib import contextmanager
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import xhs_account_identity as identity
import xhs_concurrency as concurrency
import xhs_research as legacy

WORKER = '''
import sys,time,json
from pathlib import Path
import xhs_account_identity as identity
import xhs_concurrency as c
import xhs_research as r
root=Path(sys.argv[1]);name=sys.argv[2];key=sys.argv[3];uid=sys.argv[4];budget=float(sys.argv[5])
r.account_root=lambda:root/'guards'
binding={'profile_guard_key':key,'account_uid':uid}
def log(e):
 with (root/'events').open('a') as f:f.write(json.dumps([name,e])+'\\n')
try:
 with c.browser_turn(root/name,binding,lambda:identity.account_lease(key,uid),
                     time.monotonic()+budget,root/(name+'-pause'),emit=lambda e:log(e['event'])):
  log('enter')
  while (root/(name+'-hold')).exists():time.sleep(.02)
  log('exit')
except c.QueueCheckpoint as e:log(e.reason)
except r.StopRun:log('STOP')
'''


class BrowserConcurrency(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.guards = self.root / 'guards'
        self.guards.mkdir(mode=0o700)
        self.patch = patch.object(legacy, 'account_root', return_value=self.guards)
        self.patch.start()
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None: p.kill()
            p.communicate(timeout=5)
        self.patch.stop()
        self.temp.cleanup()

    def spawn(self, name, key='a'*64, uid='1'*24, budget=5, hold=False):
        if hold: (self.root / (name+'-hold')).touch()
        p = subprocess.Popen([sys.executable, '-B', '-c', WORKER, str(self.root),name,key,uid,str(budget)],
                             cwd=Path(__file__).parent, stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        self.procs.append(p)
        return p

    def finish(self,p):
        out,err=p.communicate(timeout=8)
        self.assertEqual(p.returncode,0,err)

    def events(self):
        f=self.root/'events'
        return [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []

    def until(self, fn):
        deadline=time.monotonic()+5
        while not fn():
            self.assertLess(time.monotonic(),deadline,'worker did not make progress')
            time.sleep(.02)

    def test_fifo_turns_release_one_unit_at_a_time(self):
        a=self.spawn('A',hold=True)
        self.until(lambda:['A','enter'] in self.events())
        b=self.spawn('B');self.until(lambda:['B','waiting'] in self.events())
        c=self.spawn('C');self.until(lambda:['C','waiting'] in self.events())
        (self.root/'A-hold').unlink()
        for p in (a,b,c):self.finish(p)
        self.assertEqual([e for e in self.events() if e[1]!='waiting'],
                         [[n,e] for n in ('A','B','C') for e in ('enter','exit')])
        self.assertFalse(list((self.guards/'browser-queue').glob('*.ticket')))

    def test_unrelated_account_skips_waiting_queue(self):
        a=self.spawn('A',hold=True);self.until(lambda:['A','enter'] in self.events())
        b=self.spawn('B');self.until(lambda:['B','waiting'] in self.events())
        c=self.spawn('C','c'*64,'3'*24);self.finish(c)
        self.assertNotIn(['B','enter'],self.events())
        (self.root/'A-hold').unlink();self.finish(a);self.finish(b)

    def test_same_uid_different_profiles_serialize(self):
        identity.associate('1'*24,'a'*64);identity.associate('1'*24,'b'*64)
        a=self.spawn('A',hold=True);self.until(lambda:['A','enter'] in self.events())
        b=self.spawn('B','b'*64);self.until(lambda:['B','waiting'] in self.events())
        self.assertNotIn(['B','enter'],self.events())
        (self.root/'A-hold').unlink();self.finish(a);self.finish(b)

    def test_cancel_one_waiter_does_not_cancel_another(self):
        a=self.spawn('A',hold=True);self.until(lambda:['A','enter'] in self.events())
        b=self.spawn('B');self.until(lambda:['B','waiting'] in self.events())
        (self.root/'B-pause').touch();self.finish(b)
        self.assertIn(['B','requested'],self.events());self.assertIsNone(a.poll())
        (self.root/'A-hold').unlink();self.finish(a)

    def test_budget_does_not_count_as_completion(self):
        a=self.spawn('A',hold=True);self.until(lambda:['A','enter'] in self.events())
        b=self.spawn('B',budget=.1);self.finish(b)
        self.assertIn(['B','time_budget'],self.events());self.assertNotIn(['B','enter'],self.events())
        (self.root/'A-hold').unlink();self.finish(a)

    def test_killed_owner_ticket_does_not_block_next_task(self):
        a=self.spawn('A',hold=True);self.until(lambda:['A','enter'] in self.events())
        b=self.spawn('B');self.until(lambda:['B','waiting'] in self.events())
        a.kill();a.wait(timeout=5);self.finish(b)
        self.assertIn(['B','exit'],self.events())

    def test_stop_seen_before_next_turn(self):
        a=self.spawn('A',hold=True);self.until(lambda:['A','enter'] in self.events())
        b=self.spawn('B');self.until(lambda:['B','waiting'] in self.events())
        legacy.write_json(identity.guard_directory('a'*64)/'STOP.json',{'reason':'synthetic'})
        (self.root/'A-hold').unlink();self.finish(a);self.finish(b)
        self.assertIn(['B','STOP'],self.events());self.assertNotIn(['B','enter'],self.events())

    def test_collection_exception_is_not_replayed(self):
        binding={'profile_guard_key':'a'*64,'account_uid':'1'*24}
        calls=[]
        @contextmanager
        def acquire():
            calls.append(1)
            with identity.account_lease('a'*64,'1'*24):yield
        with self.assertRaises(legacy.CollectionBusy):
            with concurrency.browser_turn(self.root/'A',binding,acquire,time.monotonic()+3,self.root/'pause'):
                raise legacy.CollectionBusy('collection already started')
        self.assertEqual(len(calls),1)

    def test_target_claim_is_project_scoped_and_collision_is_atomic(self):
        binding={'context_id':'synthetic-context','tabs':{'detail':{'page':'A'*32}}}
        concurrency.claim_targets(self.root/'A',binding)
        concurrency.claim_targets(self.root/'A',binding)
        registry=self.guards/'browser-target-owners.json';before=registry.read_bytes()
        binding['tabs']['search']={'page':'B'*32}
        with self.assertRaises(concurrency.TargetOwned):concurrency.claim_targets(self.root/'B',binding)
        self.assertEqual(registry.read_bytes(),before)
        concurrency.claim_targets(self.root/'B',{'context_id':'synthetic-context','tabs':{'detail':{'page':'C'*32}}})

    def test_cross_project_close_rejected_before_driver_exchange(self):
        import xhs_bridge as bridge
        binding={'context_id':'synthetic-context','tabs':{'detail':{'page':'A'*32}}}
        concurrency.claim_targets(self.root/'A',binding)
        driver=bridge.Driver.__new__(bridge.Driver)
        binding['project']=str(self.root/'B')
        with patch.object(driver,'exchange') as exchange:
            with self.assertRaises(concurrency.TargetOwned):driver.call('close',binding,'detail')
            exchange.assert_not_called()

    def test_web_recovery_keeps_original_stop_semantics(self):
        import xhs_bridge as bridge
        from test_native_recovery import NativeRecoveryTests
        fixture=NativeRecoveryTests();fixture.setUp()
        try:
            fixture.attest()
            before=fixture.p.get_meta('stop')
            binding={'binding_name':'test','profile_guard_key':'a'*64,'account_uid':fixture.uid}
            with concurrency.browser_turn(fixture.p.path,binding,
                    lambda:bridge.lease(fixture.p.path,binding),time.monotonic()+3,self.root/'pause',
                    check=lambda:bridge.assert_web_project_access(fixture.p.path,fixture.uid)):
                self.assertEqual(fixture.p.get_meta('stop'),before)
            fixture.p.set_meta('stop',{'reason':'new stop'});fixture.p.db.commit()
            with self.assertRaises(legacy.StopRun):
                with concurrency.browser_turn(fixture.p.path,binding,
                        lambda:bridge.lease(fixture.p.path,binding),time.monotonic()+3,self.root/'pause',
                        check=lambda:bridge.assert_web_project_access(fixture.p.path,fixture.uid)):pass
        finally:fixture.tearDown()

    @unittest.skipUnless(hasattr(os,'fork'),'requires fork')
    def test_forked_child_cannot_keep_dead_parent_ticket_locked(self):
        code=WORKER[:WORKER.index('try:\n with c.browser_turn')]+'''
with c.browser_turn(root/name,binding,lambda:identity.account_lease(key,uid),
                    time.monotonic()+5,root/'pause'):
 pid=__import__('os').fork()
 if pid==0:
  for fd in (0,1,2):__import__('os').close(fd)
  (root/'child-ready').touch()
  end=time.monotonic()+5
  while not (root/'child-release').exists() and time.monotonic()<end:time.sleep(.02)
  __import__('os')._exit(0)
 while not (root/'child-ready').exists():time.sleep(.01)
 __import__('os')._exit(0)
'''
        p=subprocess.Popen([sys.executable,'-B','-c',code,str(self.root),'A','a'*64,'1'*24,'5'],
                           cwd=Path(__file__).parent,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        self.procs.append(p)
        try:
            self.finish(p)
            b=self.spawn('B',budget=1);self.finish(b)
            self.assertIn(['B','enter'],self.events())
        finally:(self.root/'child-release').touch()


if __name__ == '__main__':unittest.main()
