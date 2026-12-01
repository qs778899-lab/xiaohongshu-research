import unittest,tempfile,json,hashlib,copy
from pathlib import Path
from contextlib import nullcontext
from unittest.mock import patch
import xhs_fork_role_recovery as r
import xhs_current_page_recovery as current

class Driver:
    def __init__(self,error=None,page='C'*32):self.calls=[];self.profile_calls=0;self.error=error;self.page=page
    def call(self,action,b=None,role=None):
        if action=='profiles':
            self.profile_calls+=1
            return {'daemonRunning':True,'daemonVersion':'2.0.2','profiles':[] if self.error=='offline' else [
                {'contextId':'context','extensionVersion':'changed' if self.error=='extension' else '1.0.26'}]}
        self.calls.append(action);page=self.page
        if self.error in ('late-offline','mapped-disconnect') and action=='create':
            detail='SPECIFIED_PROFILE_OFFLINE' if self.error=='late-offline' else 'profile-disconnected'
            (Path(b['project'])/'bridge/last-driver-error.json').write_text(json.dumps({
                'action':action,'role':role,'error':{'code':'SPECIFIED_PROFILE_OFFLINE','detail':detail},'at':r.bridge.legacy.now()}))
            raise r.bridge.BridgeError('SPECIFIED_PROFILE_OFFLINE')
        if self.error=='unknown' and action=='create':raise r.bridge.BridgeError('COMMAND_OUTCOME_UNKNOWN')
        if action=='create':return {'page':page}
        if action=='metadata':return {'page':page,'url':'' if self.error=='blank' else 'https://www.xiaohongshu.com/explore'}
        return {'page':'D'*32 if self.error=='page' else page,'uid':'wrong' if self.error=='uid' else 'account','url':'https://www.xiaohongshu.com/explore'}

class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.p=Path(self.tmp.name);(self.p/'bridge/bindings').mkdir(parents=True)
        self.home={'roles':{'search':{'page':'A'*32,'session':'lease-search'},'detail':{'page':'B'*32,'session':'lease-detail'}}}
        self.b={'binding_name':'child','project':str(self.p),'format':'test','session':'lease','account_uid':'account','context_id':'context','extension_version':'1.0.26','profile_guard_key':'guard',
                'fork_home_verification':{'file':'original','sha256':'originalsha'},'tabs':{'detail':{'page':'B'*32,'session':'lease-detail','owned':True}},
                'retired_targets':[{'role':'search','tab':{'page':'A'*32,'session':'lease-search','owned':True},'proof':{'state':'registered_target_absent','page':'A'*32}}]}
        f=self.p/'authority.json';f.write_text(json.dumps({'parent_name':'parent','stop_hashes':{'stop':'sha'}}));self.b['web_parent_authorization']={'file':str(f),'sha256':hashlib.sha256(f.read_bytes()).hexdigest()}
        homefile=self.p/'home.json';homefile.write_text(json.dumps(self.home));self.b['fork_home_verification']={'file':str(homefile),'sha256':hashlib.sha256(homefile.read_bytes()).hexdigest()}
        probe=self.p/'probe.json';probe.write_text(json.dumps({'stops':{'stop':{'sha256':'sha'}}}))
        grant=self.p/'grant.json';grant.write_text(json.dumps({'probe_file':str(probe),'probe_sha256':hashlib.sha256(probe.read_bytes()).hexdigest()}))
        self.b['current_page_revalidation']={'file':str(grant),'sha256':hashlib.sha256(grant.read_bytes()).hexdigest()}
        self.saved=[];self.ps=[]
        replacements=[patch.object(r.xp,'project_lock',lambda p:nullcontext()),patch.object(r.bridge,'load_binding',lambda p,n:copy.deepcopy(self.b) if n=='child' else {}),
            patch.object(r.nr,'locked_stops',lambda p,b:nullcontext(['key'])),patch.object(current,'web_exceptions',return_value={'stop':'sha'}),
            patch.object(r.nr,'completed_fork_home',return_value=(self.home,{})),patch.object(r.nr.native,'open_lookup_project',return_value=type('P',(),{'close':lambda self:None})()),
            patch.object(r.bridge,'save_binding',lambda p,n,b:self.saved.append(copy.deepcopy(b)))]
        for p in replacements:p.start();self.ps.append(p)
    def tearDown(self):
        for p in reversed(self.ps):p.stop()
        self.tmp.cleanup()
    def pending_profile_failure(self,error='late-offline'):
        d=Driver(error)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,['create'])
        self.base=self.p/'bridge/binding-forks/replacements/child'/('search-'+'A'*32)
        self.original_intent=self.base.with_suffix('.intent.json').read_bytes()
        return d

    def test_profile_offline_preflight_does_not_consume_intent(self):
        d=Driver('offline')
        with self.assertRaisesRegex(r.bridge.BridgeError,'SPECIFIED_PROFILE_OFFLINE'):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[]);self.assertEqual(d.profile_calls,1)
        self.assertEqual(list((self.p/'bridge/binding-forks/replacements/child').glob('*.intent.json')),[])
        r.recover(self.p,'child','search',Driver())

    def test_changed_extension_preflight_never_creates(self):
        d=Driver('extension')
        with self.assertRaisesRegex(r.bridge.BridgeError,'EXTENSION_CHANGED_RECHECK_REQUIRED'):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_explicit_unsent_profile_resume_once_preserves_intent_and_proof(self):
        self.pending_profile_failure();d=Driver()
        r.recover(self.p,'child','search',d,resume_profile_preflight=True)
        self.assertEqual(d.calls,['create','metadata','identity']);self.assertEqual(d.profile_calls,1)
        self.assertEqual(self.base.with_suffix('.intent.json').read_bytes(),self.original_intent)
        proof=json.loads(self.base.with_suffix('.proof.json').read_text())
        self.assertIn('profile_preflight_resume',proof)
        r.effective_roles(self.p,self.saved[-1],self.home)

    def test_unsent_profile_resume_requires_explicit_mode(self):
        self.pending_profile_failure();d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[]);self.assertEqual(d.profile_calls,0)

    def test_mapped_profile_disconnect_is_not_known_unsent(self):
        self.pending_profile_failure('mapped-disconnect');d=Driver()
        with self.assertRaisesRegex(r.bridge.BridgeError,'UNSENT_PROFILE_PROOF_REQUIRED'):
            r.recover(self.p,'child','search',d,resume_profile_preflight=True)
        self.assertEqual(d.calls,[]);self.assertEqual(d.profile_calls,0)

    def test_unsent_profile_resume_rejects_wrong_error_scope_and_time(self):
        self.pending_profile_failure();path=self.p/'bridge/last-driver-error.json';original=json.loads(path.read_text())
        for key,value in [('role','detail'),('action','metadata'),('at','2000-01-01T00:00:00+00:00'),('at','invalid')]:
            error=copy.deepcopy(original);error[key]=value;path.write_text(json.dumps(error));d=Driver()
            with self.assertRaisesRegex(r.bridge.BridgeError,'UNSENT_PROFILE_PROOF_REQUIRED'):
                r.recover(self.p,'child','search',d,resume_profile_preflight=True)
            self.assertEqual(d.calls,[]);self.assertEqual(d.profile_calls,0)

    def test_unsent_profile_resume_requires_original_binding_and_stop(self):
        self.pending_profile_failure();self.b['state']='changed';d=Driver()
        with self.assertRaisesRegex(r.bridge.BridgeError,'RESUME_CONTEXT_CHANGED'):
            r.recover(self.p,'child','search',d,resume_profile_preflight=True)
        self.assertEqual(d.calls,[])
        self.b.pop('state')
        with patch.object(current,'web_exceptions',return_value={'stop':'changed'}):
            with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d,resume_profile_preflight=True)
        self.assertEqual(d.calls,[])

    def test_unsent_profile_resume_offline_keeps_one_future_opportunity(self):
        self.pending_profile_failure();d=Driver('offline')
        with self.assertRaisesRegex(r.bridge.BridgeError,'SPECIFIED_PROFILE_OFFLINE'):
            r.recover(self.p,'child','search',d,resume_profile_preflight=True)
        self.assertFalse(self.base.with_suffix('.profile-resume-intent.json').exists())
        r.recover(self.p,'child','search',Driver(),resume_profile_preflight=True)

    def test_unsent_profile_resume_unknown_outcome_never_repeats(self):
        self.pending_profile_failure();d=Driver('unknown')
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d,resume_profile_preflight=True)
        second=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',second,resume_profile_preflight=True)
        with self.assertRaises(Exception):r.recover(self.p,'child','search',second,resume_known_created='C'*32)
        self.assertEqual(d.calls,['create']);self.assertEqual(second.calls,[])

    def test_unsent_profile_created_blank_resumes_without_another_create(self):
        self.pending_profile_failure()
        with self.assertRaises(Exception):r.recover(self.p,'child','search',Driver('blank'),resume_profile_preflight=True)
        d=Driver();r.recover(self.p,'child','search',d,resume_known_created='C'*32)
        self.assertEqual(d.calls,['metadata','identity'])
        r.effective_roles(self.p,self.saved[-1],self.home)

    def test_unsent_profile_proof_tamper_refuses_later_projection(self):
        self.pending_profile_failure();r.recover(self.p,'child','search',Driver(),resume_profile_preflight=True)
        path=self.base.with_suffix('.profile-preflight-error.json');path.write_text(path.read_text()+' ')
        with self.assertRaises(Exception):r.effective_roles(self.p,self.saved[-1],self.home)
    def test_valid_missing_role_append_proof_and_same_session(self):
        d=Driver();o=r.recover(self.p,'child','search',d);self.assertTrue(o['home_verified']);self.assertEqual(d.calls,['create','metadata','identity']);self.assertEqual(self.saved[0]['tabs']['search']['session'],'lease-search');self.assertEqual(self.saved[0]['fork_home_verification'],self.b['fork_home_verification']);r.effective_roles(self.p,self.saved[0],self.home)
    def test_no_absence_proof_refuses_before_create(self):
        self.b['retired_targets']=[];d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])
    def test_wrong_absence_id_refuses(self):
        self.b['retired_targets'][0]['proof']['page']='F'*32;d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])
    def test_unknown_create_consumes_and_never_retries(self):
        d=Driver('unknown')
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,['create']);self.assertEqual(self.saved,[])
    def test_wrong_uid_no_adoption(self):
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',Driver('uid'))
        self.assertEqual(self.saved,[])
    def test_wrong_actual_page_no_adoption(self):
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',Driver('page'))
        self.assertEqual(self.saved,[])
    def test_grant_historical_projection_only_exact_role(self):
        r.recover(self.p,'child','search',Driver());b=self.saved[0]
        historical=r.grant_validation_binding(self.p,b)
        self.assertEqual(historical['tabs']['search']['page'],'A'*32)
        self.assertEqual(historical['tabs']['detail'],b['tabs']['detail'])
        self.assertEqual(b['tabs']['search']['page'],'C'*32)
    def test_changed_uid_or_grant_cannot_project(self):
        r.recover(self.p,'child','search',Driver());b=self.saved[0]
        b['account_uid']='wrong'
        with self.assertRaises(Exception):r.grant_validation_binding(self.p,b)
    def test_wrong_retired_session_cannot_create(self):
        self.b['retired_targets'][0]['tab']['session']='wrong';d=Driver()
        with self.assertRaises(Exception):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])
    def test_known_created_resume_never_creates_again(self):
        first=Driver('blank')
        with self.assertRaises(Exception):r.recover(self.p,'child','search',first)
        self.assertEqual(first.calls,['create','metadata']);self.assertEqual(self.saved,[])
        second=Driver();r.recover(self.p,'child','search',second,resume_known_created='C'*32)
        self.assertEqual(second.calls,['metadata','identity']);self.assertEqual(len(self.saved),1)
    def test_unknown_create_cannot_resume(self):
        with self.assertRaises(Exception):r.recover(self.p,'child','search',Driver('unknown'))
        d=Driver()
        with self.assertRaises(Exception):r.recover(self.p,'child','search',d,resume_known_created='C'*32)
        self.assertEqual(d.calls,[])
    def test_resume_wrong_created_id_refuses(self):
        with self.assertRaises(Exception):r.recover(self.p,'child','search',Driver('blank'))
        d=Driver()
        with self.assertRaises(Exception):r.recover(self.p,'child','search',d,resume_known_created='E'*32)
        self.assertEqual(d.calls,[])
    def test_resume_changed_beforebinding_refuses(self):
        with self.assertRaises(Exception):r.recover(self.p,'child','search',Driver('blank'))
        self.b['state']='changed';d=Driver()
        with self.assertRaises(Exception):r.recover(self.p,'child','search',d,resume_known_created='C'*32)
        self.assertEqual(d.calls,[])
    def test_tampered_proof_refused(self):
        r.recover(self.p,'child','search',Driver());b=self.saved[0];f=Path(b['fork_role_replacements']['search']['file']);f.write_text(f.read_text()+' ')
        with self.assertRaises(Exception):r.effective_roles(self.p,b,self.home)

    def retire_first_replacement(self):
        r.recover(self.p,'child','search',Driver())
        self.b=copy.deepcopy(self.saved[-1]);slot=self.b['tabs'].pop('search')
        self.b['retired_targets'].append({'role':'search','tab':slot,
            'proof':{'state':'registered_target_absent','page':slot['page']}})
        self.saved.clear()

    def test_second_generation_chains_tip_preserves_v1_and_projects_original_home(self):
        self.retire_first_replacement()
        previous=copy.deepcopy(self.b['fork_role_replacements']['search'])
        old_bytes=Path(previous['file']).read_bytes()
        # Missing real final slot is never acceptable to ordinary callers.
        with self.assertRaises(r.bridge.BridgeError):r.effective_roles(self.p,self.b,self.home)
        d=Driver(page='E'*32);out=r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,['create','metadata','identity'])
        self.assertTrue(out['home_verified']);b=self.saved[-1]
        pointer=b['fork_role_replacements']['search'];record=json.loads(Path(pointer['file']).read_text())
        self.assertEqual(record['kind'],'guarded_fork_role_replacement_v2')
        self.assertEqual(record['previous_replacement'],previous)
        self.assertEqual(Path(pointer['file']).name,'search-'+'C'*32+'.proof.json')
        self.assertEqual(record['retirement']['tab']['page'],'C'*32)
        self.assertEqual(Path(previous['file']).read_bytes(),old_bytes)
        self.assertEqual(r.effective_roles(self.p,b,self.home)['search']['page'],'E'*32)
        historical=r.grant_validation_binding(self.p,b)
        self.assertEqual(historical['tabs']['search']['page'],'A'*32)
        self.assertEqual(b['tabs']['search']['page'],'E'*32)
        # Validation only projected the missing tip in memory, never adopted it.
        self.assertNotIn('search',self.b['tabs'])

    def test_second_generation_missing_tip_retirement_refuses_before_create(self):
        self.retire_first_replacement();self.b['retired_targets'].pop();d=Driver(page='E'*32)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_second_generation_wrong_or_duplicate_retired_tip_refuses(self):
        self.retire_first_replacement();tip=self.b['retired_targets'][-1];d=Driver(page='E'*32)
        tip['tab']['session']='other'
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        tip['tab']['session']='lease-search';self.b['retired_targets'].append(copy.deepcopy(tip))
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_second_generation_unknown_create_is_never_repeated(self):
        self.retire_first_replacement();d=Driver('unknown',page='E'*32)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        with self.assertRaises(Exception):r.recover(self.p,'child','search',d,resume_known_created='E'*32)
        self.assertEqual(d.calls,['create']);self.assertEqual(self.saved,[])

    def test_second_generation_known_create_resume_keeps_previous_pointer(self):
        self.retire_first_replacement();previous=copy.deepcopy(self.b['fork_role_replacements']['search'])
        with self.assertRaises(Exception):r.recover(self.p,'child','search',Driver('blank',page='E'*32))
        d=Driver(page='E'*32);r.recover(self.p,'child','search',d,resume_known_created='E'*32)
        self.assertEqual(d.calls,['metadata','identity'])
        record=json.loads(Path(self.saved[-1]['fork_role_replacements']['search']['file']).read_text())
        self.assertEqual(record['previous_replacement'],previous)

    def test_second_generation_reusing_original_or_other_role_page_refuses_adoption(self):
        self.retire_first_replacement();d=Driver(page='A'*32)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(self.saved,[])

    def test_second_generation_current_stop_mismatch_refuses_before_create(self):
        self.retire_first_replacement();d=Driver(page='E'*32)
        with patch.object(current,'web_exceptions',return_value={'stop':'new-stop'}):
            with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_second_generation_old_chain_uid_grant_and_session_changes_refuse(self):
        self.retire_first_replacement();original=copy.deepcopy(self.b)
        for key,value in [('account_uid','wrong'),('session','changed'),
                          ('current_page_revalidation',{'file':'wrong','sha256':'0'*64})]:
            self.b=copy.deepcopy(original);self.b[key]=value;d=Driver(page='E'*32)
            with self.assertRaises(Exception):r.recover(self.p,'child','search',d)
            self.assertEqual(d.calls,[])

    def test_cycle_detection_and_wrong_role_in_link(self):
        self.retire_first_replacement();r.recover(self.p,'child','search',Driver(page='E'*32));b=self.saved[-1]
        pointer=b['fork_role_replacements']['search'];record=json.loads(Path(pointer['file']).read_text())
        # Real SHA checks already reject rewritten bytes. Also exercise the
        # recursion guard independently of cryptographic fixed-point impossibility.
        record['previous_replacement']=copy.deepcopy(pointer)
        real_read=r.nr.read_json
        def cycle_read(path,sha=None):
            if str(path)==pointer['file']:return record,pointer['sha256']
            return real_read(path,sha)
        with patch.object(r.nr,'read_json',side_effect=cycle_read):
            with self.assertRaisesRegex(r.bridge.BridgeError,'FORK_REPLACEMENT_CHAIN_CYCLE'):
                r.effective_roles(self.p,b,self.home)
        record['role']='detail'
        with patch.object(r.nr,'read_json',side_effect=cycle_read):
            with self.assertRaises(r.bridge.BridgeError):r.effective_roles(self.p,b,self.home)

    def test_second_generation_old_proof_tamper_refuses(self):
        self.retire_first_replacement();previous=copy.deepcopy(self.b['fork_role_replacements']['search'])
        r.recover(self.p,'child','search',Driver(page='E'*32));b=self.saved[-1]
        f=Path(previous['file']);f.write_text(f.read_text()+' ')
        with self.assertRaises(r.bridge.BridgeError):r.effective_roles(self.p,b,self.home)

    def test_third_generation_resolves_complete_chain(self):
        self.retire_first_replacement();r.recover(self.p,'child','search',Driver(page='E'*32))
        self.b=copy.deepcopy(self.saved[-1]);slot=self.b['tabs'].pop('search')
        self.b['retired_targets'].append({'role':'search','tab':slot,
            'proof':{'state':'registered_target_absent','page':slot['page']}})
        self.saved.clear();r.recover(self.p,'child','search',Driver(page='F'*32))
        b=self.saved[-1];roles,chains=r._resolve_roles(self.p,b,self.home)
        self.assertEqual(roles['search']['page'],'F'*32);self.assertEqual(len(chains['search']),3)
        self.assertEqual(r.grant_validation_binding(self.p,b)['tabs']['search']['page'],'A'*32)

    def test_archived_before_binding_tamper_rejected(self):
        self.retire_first_replacement()
        pointer=self.b['fork_role_replacements']['search'];proof=json.loads(Path(pointer['file']).read_text())
        intent=json.loads(Path(proof['intent']['file']).read_text())
        f=Path(intent['before_binding']['file']);f.write_text(f.read_text()+' ');d=Driver(page='E'*32)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

class InheritedRecovery(unittest.TestCase):
    setUp=Recovery.setUp
    tearDown=Recovery.tearDown
    retire_first_replacement=Recovery.retire_first_replacement

    def inherit(self,kind=None):
        self.b.pop('current_page_revalidation')
        self.b['binding_kind']=kind or r.nr.MANUAL_FORK_KIND
        self.b['authorization']='Continue the existing read-only research task'
        self.b['manual_excluded_note_ids']=[]
        path=r.nr.fork_path(self.p,'intents','inherited-authority')
        path.parent.mkdir(parents=True,exist_ok=True)
        record={'kind':self.b['binding_kind'],'scope':'rendered_public_web_only',
                'intent_id':'inherited-authority','project':str(self.p),
                'child_name':'child','child_projection':r.nr.fork_projection(self.b),
                'stop_hashes':{'stop':'sha'}}
        path.write_text(json.dumps(record))
        self.b['web_parent_authorization']={'file':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
        patcher=patch.object(r.nr,'fork_authority',return_value={'stop':'sha'})
        self.validator=patcher.start();self.ps.append(patcher)
        patcher=patch.object(r.bridge,'assert_web_project_access',return_value=None)
        patcher.start();self.ps.append(patcher)

    def test_inherited_manual_parent_can_replace_only_missing_role(self):
        self.inherit();d=Driver()
        with patch.object(current,'web_exceptions',side_effect=AssertionError('wrong grant validator')):
            out=r.recover(self.p,'child','search',d)
        self.assertTrue(out['home_verified'])
        self.assertEqual(d.calls,['create','metadata','identity'])
        self.assertEqual(self.saved[-1]['tabs']['detail'],self.b['tabs']['detail'])
        self.assertEqual(self.saved[-1]['tabs']['search']['session'],'lease-search')
        self.assertIs(self.validator.call_args.kwargs['home_required'],False)
        self.assertEqual(self.validator.call_args.args[1]['tabs']['search']['page'],'A'*32)
        self.assertNotIn('search',self.b['tabs'])
        r.effective_roles(self.p,self.saved[-1],self.home)

    def test_inherited_direct_parent_also_uses_its_typed_authority(self):
        self.inherit(r.nr.FORK_KIND);d=Driver()
        out=r.recover(self.p,'child','search',d)
        self.assertTrue(out['home_verified'])
        self.assertEqual(d.calls,['create','metadata','identity'])
        self.assertEqual(r.grant_validation_binding(self.p,self.saved[-1])['tabs']['search']['page'],'A'*32)

    def test_inherited_stop_change_refuses_before_create(self):
        self.inherit();self.validator.return_value={'stop':'changed'};d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_inherited_parent_validation_failure_never_creates(self):
        self.inherit();self.validator.side_effect=r.bridge.BridgeError('FORK_PARENT_GRANT_CHANGED');d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_inherited_project_stop_never_creates(self):
        self.inherit();d=Driver()
        with patch.object(r.bridge,'assert_web_project_access',side_effect=r.bridge.legacy.StopRun('project stopped')):
            with self.assertRaises(r.bridge.legacy.StopRun):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])
        self.validator.assert_not_called()

    def test_inherited_wrong_scope_is_rejected_even_with_valid_file_hash(self):
        self.inherit();path=Path(self.b['web_parent_authorization']['file']);record=json.loads(path.read_text())
        record['scope']='another-channel';path.write_text(json.dumps(record))
        self.b['web_parent_authorization']['sha256']=hashlib.sha256(path.read_bytes()).hexdigest();d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_inherited_authority_bytes_change_refuses_before_create(self):
        self.inherit();path=Path(self.b['web_parent_authorization']['file']);path.write_text(path.read_text()+' ');d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_inherited_context_change_refuses_before_create(self):
        self.inherit();self.b['context_id']='another-context';d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])

    def test_invalid_present_current_grant_never_downgrades_to_inherited(self):
        self.inherit();self.b['current_page_revalidation']={};d=Driver()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,[])
        self.validator.assert_not_called()

    def test_inherited_wrong_uid_does_not_adopt_role(self):
        self.inherit()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',Driver('uid'))
        self.assertEqual(self.saved,[])

    def test_inherited_unknown_creation_is_never_repeated(self):
        self.inherit();d=Driver('unknown')
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',d)
        self.assertEqual(d.calls,['create'])

    def test_inherited_known_created_resume_does_not_recreate(self):
        self.inherit()
        with self.assertRaises(r.bridge.BridgeError):r.recover(self.p,'child','search',Driver('blank'))
        d=Driver();r.recover(self.p,'child','search',d,resume_known_created='C'*32)
        self.assertEqual(d.calls,['metadata','identity'])
        r.effective_roles(self.p,self.saved[-1],self.home)

    def test_inherited_second_generation_preserves_immutable_chain(self):
        self.inherit();self.retire_first_replacement()
        prior=copy.deepcopy(self.b['fork_role_replacements']['search']);raw=Path(prior['file']).read_bytes()
        r.recover(self.p,'child','search',Driver(page='E'*32));b=self.saved[-1]
        record=json.loads(Path(b['fork_role_replacements']['search']['file']).read_text())
        self.assertEqual(record['previous_replacement'],prior)
        self.assertEqual(record['current_grant']['authorization'],self.b['web_parent_authorization'])
        self.assertEqual(Path(prior['file']).read_bytes(),raw)
        self.assertEqual(r.effective_roles(self.p,b,self.home)['search']['page'],'E'*32)

    def test_inherited_grant_reference_change_invalidates_existing_proof(self):
        self.inherit();r.recover(self.p,'child','search',Driver());b=self.saved[-1]
        b['web_parent_authorization']['sha256']='0'*64
        with self.assertRaises(r.bridge.BridgeError):r.effective_roles(self.p,b,self.home)

if __name__=='__main__':unittest.main()
