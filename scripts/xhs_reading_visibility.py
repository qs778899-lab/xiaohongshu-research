"""Bounded, source-recorded preparation for authorized owned reading surfaces."""
import hashlib,json,math,os,subprocess,sys,time
from pathlib import Path
import xhs_bridge as bridge
import xhs_project as xp
from datetime import datetime


def activate_chrome():
    if sys.platform!='darwin':return False
    subprocess.run(['/usr/bin/osascript','-e','tell application "Google Chrome" to activate'],
                   shell=False,check=True,timeout=5,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return True


def helper_session(binding,role,url):
    slot=binding['tabs'][role]
    helper_key=hashlib.sha256(xp.dumps({'context':binding['context_id'],'session':slot['session'],
                                      'page':slot['page'],'url':url}).encode()).hexdigest()[:40]
    return 'xhs-focus-'+helper_key


def reveal_owned_page(binding,role,url):
    runtime=binding['runtime'];slot=binding['tabs'][role]
    cfg={'packageRoot':runtime['package_root'],'contextId':binding['context_id'],
         'extensionVersion':bridge.effective_extension_version(binding),'session':slot['session'],
         'page':slot['page'],'uid':binding['account_uid'],'url':url,'owned':True,'windowMode':'foreground',
         'helperSession':helper_session(binding,role,url)}
    env={k:v for k,v in os.environ.items() if not k.startswith('OPENCLI_')}
    env.update(OPENCLI_CONFIG_DIR=runtime['config_dir'],OPENCLI_CACHE_DIR=runtime['cache_dir'])
    try:
        result=subprocess.run([runtime['node'],str(Path(__file__).with_suffix('.mjs'))],input=json.dumps(cfg),
            capture_output=True,text=True,env=env,timeout=45);packet=json.loads(result.stdout)
    except (OSError,subprocess.SubprocessError,ValueError):raise bridge.BridgeError('READING_REVEAL_OUTCOME_UNKNOWN') from None
    if packet.get('ok') is not True:
        error=bridge.BridgeError(packet.get('code','READING_REVEAL_OUTCOME_UNKNOWN'));error.recovery_details=packet;raise error
    return packet['data']


def ensure_visible(project,binding,driver,role,url,*,sleep=time.sleep,activate_app=activate_chrome,reveal=reveal_owned_page,clock=time.time):
    """One attempt per loss episode; failed/unknown actions never reset."""
    slot=binding['tabs'][role]
    if bridge.authorized_window_mode(binding,role)!='foreground':
        raise bridge.BridgeError('OWNED_FOREGROUND_AUTHORIZATION_REQUIRED')
    expected={'page':slot['page'],'url':url,'uid':binding['account_uid']}
    observations=[]
    def observe(epoch=None):
        value=driver.call('reading_state',binding,role)
        if value.get('uid')!=expected['uid']:raise bridge.BridgeError('ACCOUNT_MISMATCH')
        if any(value.get(k)!=expected[k] for k in ['page','url']):raise bridge.BridgeError('UNEXPECTED_TARGET_CHANGE')
        timestamp=value.get('documentTimeOrigin')
        if type(timestamp) not in (int,float) or not math.isfinite(timestamp) or timestamp<=0 or not isinstance(value.get('visible'),bool):
            raise bridge.BridgeError('READING_STATE_UNCONFIRMED')
        if epoch is not None and timestamp!=epoch:raise bridge.BridgeError('READING_DOCUMENT_CHANGED')
        value=dict(value,readingObservedAt=xp.legacy.now());observations.append(value);return value
    first=observe();epoch=first['documentTimeOrigin']
    key=hashlib.sha256(xp.dumps({'context':binding['context_id'],'session':slot['session'],
                                **expected,'document':epoch}).encode()).hexdigest()
    root=Path(project)/'bridge/reading-visibility'/key;directory=root
    from xhs_window_restore import archive
    submitted=False;app_submitted=False;app_attempted=False;intent=None;reveal_result=None
    try:
        if first['visible']:
            sleep(.2);second=observe(epoch)
            if second['visible']:return dict(second,stable_visibility_verified=True,recovery_attempted=False)
        # A verified successful recovery is not a lifetime foreground lock. A
        # later, independently observed loss may start a new bounded episode.
        # An attempt without a successful result never qualifies, even if code changes.
        episodes=sorted((root/'episodes').glob('[0-9][0-9][0-9][0-9]/intent.json'))
        if episodes:directory=episodes[-1].parent
        prior_success=None
        prior_file=directory/'result.json'
        if (directory/'intent.json').exists() and prior_file.is_file():
            previous=json.loads(prior_file.read_text())
            verified_at=previous.get('verified_at_unix') or datetime.fromisoformat(previous['at']).timestamp()
            if previous.get('stable_visibility_verified') is True and clock()-verified_at>=10:
                prior_success={'file':str(prior_file),'sha256':hashlib.sha256(prior_file.read_bytes()).hexdigest()}
                directory=root/'episodes'/f'{len(episodes)+1:04d}'
        used=(directory/'intent.json').exists()
        if not used:
            intent=archive(directory/'intent.json',{'kind':'owned_reading_visibility_intent_v1',
                'at':xp.legacy.now(),'binding':binding['binding_name'],'role':role,
                'expected':expected,'documentTimeOrigin':epoch,'before':first,
                'maximum_original_selection_calls':2,'maximum_owned_helper_leases':1,'maximum_app_activation_calls':1,
                'helper_session':helper_session(binding,role,url),
                'prior_success':prior_success,'new_visibility_loss':observations[-1],
                'authorization':binding['app_foreground_authorization'],
                'navigation_allowed':False,'faults_or_stops_cleared':False})
            submitted=True
            selected=driver.call('activate',binding,role)
            if selected.get('activated')!=slot['page'] or selected.get('windowFocusRequested') is not False:
                raise bridge.BridgeError('READING_SELECTION_UNCONFIRMED')
            after_selection=observe(epoch)
            if not after_selection['visible']:
                reveal_result=reveal(binding,role,url)
                if (reveal_result.get('revealed')!=slot['page'] or reveal_result.get('windowFocusRequested') is not True
                        or reveal_result.get('helperClosed') is not True):
                    raise bridge.BridgeError('READING_SELECTION_UNCONFIRMED')
                after_selection=observe(epoch)
            if not after_selection['visible']:
                app_attempted=True
                try:app_submitted=activate_app()
                except (OSError,subprocess.SubprocessError):raise bridge.BridgeError('TARGET_NOT_VISIBLE') from None
        stable=0;last=observations[-1]
        for index in range(4):
            sleep(.3 if stable else 1)
            last=observe(epoch);stable=stable+1 if last['visible'] else 0
            # A focused container can briefly report visible before the app
            # settles. Use the same episode's single authorized app action if
            # the later stable checks observe loss; never replay an old intent.
            if not last['visible'] and submitted and not app_attempted:
                app_attempted=True
                try:app_submitted=activate_app()
                except (OSError,subprocess.SubprocessError):raise bridge.BridgeError('TARGET_NOT_VISIBLE') from None
            if stable>=2:
                result={'kind':'owned_reading_visibility_result_v1','at':xp.legacy.now(),
                    'observations':observations,'selection_submitted':submitted,
                    'app_activation_submitted':app_submitted,'reveal_result':reveal_result,'stable_visibility_verified':True,
                    'verified_at_unix':clock(),
                    'semantic_reviewed':False,'complete':False,'faults_or_stops_cleared':False}
                if not (directory/'result.json').exists():archive(directory/'result.json',result)
                return dict(last,stable_visibility_verified=True,recovery_attempted=submitted)
        raise bridge.BridgeError('TARGET_NOT_VISIBLE')
    except Exception as exc:
        # Every failure retains the actual states, including successful commands
        # followed by an invisible document. Unknown actions are not resubmitted.
        stamp=str(time.time_ns())
        ref=archive(directory/('failure-'+stamp+'.json'),{'kind':'owned_reading_visibility_failure_v1',
            'at':xp.legacy.now(),'code':getattr(exc,'code',type(exc).__name__),
            'intent':intent,'observations':observations,'selection_submitted':submitted,
            'app_activation_submitted':app_submitted,'reveal_result':reveal_result,
            'recovery_details':getattr(exc,'recovery_details',None),'no_automatic_action_replay':True,
            'semantic_reviewed':False,'complete':False,'faults_or_stops_cleared':False})
        exc.diagnostic_file=ref['file']
        raise
