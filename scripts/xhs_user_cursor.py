"""Project-local rendered-user checkpoints. No browser or semantic decisions."""
import hashlib,json,re
from pathlib import Path
import xhs_bridge as bridge
import xhs_project as xp
from xhs_window_restore import archive,require


def digest(value):
    return hashlib.sha256(xp.dumps(value).encode()).hexdigest()


def scope(binding,task):
    tab=binding['tabs']['search']
    return {'binding':binding['binding_name'],'uid':binding['account_uid'],
            'context':binding['context_id'],'session':tab['session'],'page':tab['page'],
            'query_task':task['id'],'query':task['payload']['target']}


class Stream:
    def __init__(self,project,name,identity):
        require(re.fullmatch(r'[A-Za-z0-9_-]{1,100}',name or ''),'USER_STREAM_NAME_REQUIRED')
        self.base=Path(project)/'bridge/user-search/streams'/name
        self.path=self.base/'head.json';self.identity=identity
        require(not any(p.is_symlink() for p in [self.base,self.base.parent,self.path]),'USER_STREAM_PATH_CHANGED')
        self.head=json.loads(self.path.read_text()) if self.path.exists() else {'scope':identity,'cursor':None,'pending':None}
        require(self.head.get('scope')==identity,'USER_STREAM_SCOPE_CHANGED')
        self.cursor=self.read(self.head.get('cursor')) if self.head.get('cursor') else None
        if self.cursor:require(self.cursor.get('scope')==identity,'USER_STREAM_SCOPE_CHANGED')

    def read(self,ref):
        f=Path(ref['file'])
        require(f.parent==self.base/'cursors' and f.name==ref['sha256']+'.json' and not f.is_symlink(),
                'USER_STREAM_CURSOR_INVALID')
        raw=f.read_bytes();require(hashlib.sha256(raw).hexdigest()==ref['sha256'],'USER_STREAM_CURSOR_CHANGED')
        value=json.loads(raw)
        require(value.get('kind')=='rendered_user_cursor_v1' and isinstance(value.get('seen'),dict),
                'USER_STREAM_CURSOR_INVALID')
        return value

    def save_head(self):
        require(not self.path.is_symlink(),'USER_STREAM_PATH_CHANGED')
        xp.legacy.write_json(self.path,self.head)

    def begin(self,intent):
        require(not self.head.get('pending'),'USER_STREAM_RECONCILIATION_REQUIRED')
        self.head['pending']={'intent':intent,'at':xp.legacy.now()};self.save_head()

    def seed(self,result_file):
        require(not self.head.get('cursor') and not self.head.get('pending'),'USER_STREAM_ALREADY_STARTED')
        f=Path(result_file).resolve();root=self.base.parent.parent
        require(f.parent==root/'intents' and f.name.endswith('.result.json') and not f.is_symlink(),
                'USER_STREAM_SEED_SOURCE_REQUIRED')
        result=json.loads(f.read_text());ref=result.get('intent',{});intent_file=Path(ref.get('file',''))
        require(intent_file.parent==root/'intents' and not intent_file.is_symlink()
                and hashlib.sha256(intent_file.read_bytes()).hexdigest()==ref.get('sha256'),
                'USER_STREAM_SEED_SOURCE_CHANGED')
        intent=json.loads(intent_file.read_text())
        require(result.get('ok') is True and result.get('notes_channel_restored') is True
                and all(intent.get(k)==self.identity[k] for k in ['binding','uid','page','query_task','query']),
                'USER_STREAM_SEED_SCOPE_CHANGED')
        seen={};frontier=None;last=None
        for ref in result.get('snapshots',[]):
            source=Path(ref['file']);raw=source.read_bytes()
            require(source.parent==root/'raw' and not source.is_symlink()
                    and hashlib.sha256(raw).hexdigest()==ref['sha256'],'USER_STREAM_SEED_SOURCE_CHANGED')
            snapshot=json.loads(raw);last=snapshot['data']
            require(snapshot.get('query')==self.identity['query'] and snapshot.get('query_task')==self.identity['query_task']
                    and last.get('uid')==self.identity['uid'] and last.get('page')==self.identity['page']
                    and last.get('selected')==['用户'],'USER_STREAM_SEED_SCOPE_CHANGED')
            for user in last.get('users',[]):seen[user['uid']]=signature(user)
            if not last.get('loading') and not last.get('gap') and not last.get('rowsTruncated'):frontier=boundary(last)
        require(seen and frontier,'USER_STREAM_SEED_SOURCE_REQUIRED')
        ended=result.get('explicit_end_observed') is True
        require(not ended or last.get('explicitEnd') is True,'USER_STREAM_SEED_END_UNCONFIRMED')
        return self.commit(seen,frontier,ended,{'file':str(f),'sha256':hashlib.sha256(f.read_bytes()).hexdigest()})

    def commit(self,seen,frontier,ended,receipt):
        value={'kind':'rendered_user_cursor_v1','at':xp.legacy.now(),'scope':self.identity,
               'previous':self.head.get('cursor'),'seen':seen,'frontier':frontier,
               'explicit_end':ended,'result':receipt,'semantic_reviewed':False}
        sha=digest(value);ref=archive(self.base/'cursors'/(sha+'.json'),value)
        self.head.update(cursor=ref,pending=None);self.save_head();self.cursor=value
        return ref

    def reconcile(self,observation):
        require(self.head.get('pending'),'USER_STREAM_NOT_PENDING')
        sha=digest(observation)
        ref=archive(self.base/'reconciliations'/(sha+'.json'),observation)
        self.head.update(pending=None,last_reconciliation=ref);self.save_head()
        return ref


def signature(user):
    return digest({k:user.get(k) for k in ['uid','name','text']})


def reached(frontier,data):
    if not frontier:return True
    current=data.get('position') or {};old=frontier.get('position') or {}
    top=current.get('scrollTop');wanted=old.get('scrollTop')
    if not isinstance(top,(float,int)) or not isinstance(wanted,(float,int)):return False
    ids={u['uid'] for u in data.get('users',[])}
    return bool(ids.intersection(frontier.get('anchors',[]))) and top>=wanted-2


def boundary(data):
    users=data.get('users',[])
    return {'position':data.get('position'),'anchors':[u['uid'] for u in users[-3:]]}
