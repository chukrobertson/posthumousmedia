"""Explicit public projection and a separate, non-inference GitHub publisher.

No model, memory-record, prompt, corpus, diary, source notebook or Seance serializer
is reachable from this module. Its only publication inputs are public Agora posts
and completed, production-authored Deadcasts/DeDTalks.
"""
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from datetime import datetime
from xml.etree import ElementTree as ET
from email.utils import format_datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from studio.models import AgoraPost, AgoraInvitation, AgoraSession, Generation, GovernorConfig, Persona
from studio.services import conservation
from studio.services import publication_safety
from studio.services.coordination import host_lock

BRANCH='public-feed'
UNIT='posthumous-studio-public-feed.service'
REPOSITORY=re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$')
RUNTIME=settings.BASE_DIR/'ops/runtime/public-feed'
CONFIG=settings.BASE_DIR/'ops/runtime/publication.json'
DC='http://purl.org/dc/elements/1.1/'
STUDIO_RSS='https://chukrobertson.github.io/posthumousmedia/ns/rss/1.0'
ET.register_namespace('dc',DC)
ET.register_namespace('studio',STUDIO_RSS)


class PublicationError(RuntimeError):
    pass


def encode(value):
    return (json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode()


def atomic_write(path, body):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    descriptor,name=tempfile.mkstemp(prefix='.'+path.name+'-',dir=path.parent)
    try:
        with os.fdopen(descriptor,'wb') as handle:handle.write(body)
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)


def read_config():
    try:
        config=json.loads(CONFIG.read_text())
    except FileNotFoundError:return {'enabled':False,'repository':'','interval_seconds':60}
    except (ValueError,OSError) as exc:raise PublicationError('The local publication configuration cannot be read.') from exc
    if not REPOSITORY.fullmatch(config.get('repository','')) or config['repository'].split('/')[1] in ('.','..'):
        raise PublicationError('Choose a GitHub repository in owner/name form.')
    if type(config.get('enabled')) is not bool:raise PublicationError('The publication switch must be true or false.')
    return config


def configure(repository, enabled, *, since=None):
    if not REPOSITORY.fullmatch(repository) or repository.split('/')[1] in ('.','..'):raise PublicationError('Choose a GitHub repository in owner/name form.')
    if since:
        try:
            value=datetime.fromisoformat(since)
            if value.tzinfo is None:raise ValueError()
        except ValueError as exc:raise PublicationError('The publication start needs an ISO timestamp with timezone.') from exc
    config={'repository':repository,'enabled':bool(enabled),'since':since,'interval_seconds':60,
            'branch':BRANCH,'site_url':f'https://{repository.split("/")[0]}.github.io/{repository.split("/")[1]}/'}
    atomic_write(CONFIG,encode(config));return config


def _author(persona, human_label='Owner'):
    return {'id':f'persona-{persona.pk}' if persona else 'owner','name':persona.name if persona else human_label or 'Owner',
            'kind':'persona' if persona else 'human'}


@transaction.atomic
def public_items(since=None):
    """An allowlist, never a model_to_dict/dumpdata or raw-history export."""
    production=conservation.production_personas()
    production_ids=set(production.values_list('pk',flat=True))
    posts=AgoraPost.objects.filter(thread__is_test=False,message__status='complete').filter(
        Q(message__persona__isnull=True)|Q(message__persona__in=production)).filter(
        Q(operation__isnull=True)|Q(operation__status='succeeded'))
    if since:posts=posts.filter(created_at__gte=since)
    items=[]
    invitations=AgoraInvitation.objects.select_related('recipient').only('id','post_id','recipient__id','recipient__name')
    for post in posts.select_related('message__persona').only('id','thread_id','parent_id','kind','human_label','created_at',
            'message__id','message__persona__id','message__persona__name','message__content').prefetch_related(
                Prefetch('invitations',queryset=invitations)).order_by('id'):
        items.append({'id':f'agora-{post.pk}','kind':'agora','action':post.kind,
            'thread_id':f'thread-{post.thread_id}','reply_to':f'agora-{post.parent_id}' if post.parent_id else None,
            'author':_author(post.author,post.human_label),'body':post.body,'published_at':post.created_at.isoformat(),
            'addressed_to':[_author(i.recipient) for i in post.invitations.all() if i.recipient_id in production_ids]})
    # A mixed original/test generation is not an eligible public work. Requiring
    # any eligible author alone would leak a test's other participants/content.
    works=Generation.objects.filter(kind__in=['deadtalk','deadcast'],status='complete',personas__in=production).distinct()
    if since:works=works.filter(created_at__gte=since)
    for work in works.only('id','kind','title','markdown','created_at').prefetch_related(
            Prefetch('personas',queryset=Persona.objects.only('id','name'))).order_by('id'):
        authors=list(work.personas.all())
        if any(p.pk not in production_ids for p in authors):continue
        item={'id':f'work-{work.pk}','kind':work.kind,'title':work.title,
            'authors':[_author(p) for p in authors],'body':work.markdown,'published_at':work.created_at.isoformat()}
        if work.kind=='deadcast':
            from studio.services.deadcast import transcript_integrity
            item['transcript_integrity']=transcript_integrity(work.markdown,[p.name for p in authors])
        items.append(item)
    return sorted(items,key=lambda item:(item['published_at'],item['id']))


def activity():
    """Only public window state; no telemetry, process IDs, requests or private activity."""
    cfg=GovernorConfig.objects.filter(pk=1).first()
    if not cfg or not cfg.autonomous_enabled or not cfg.worker_enabled:return {'state':'paused','ends_at':None}
    session=AgoraSession.objects.filter(status__in=['running','starting'],ends_at__gt=timezone.now()).first()
    if session:return {'state':'window_open','ends_at':session.ends_at.isoformat()}
    from studio.services.governor import window
    current,_=window(cfg)
    return {'state':'window_open' if current else 'authorized','ends_at':current['end'].isoformat() if current else None}


def build_export(config, previous=None):
    with transaction.atomic():
        items=public_items(config.get('since'));state=activity()
    try:publication_safety.require_safe({'items':items,'site_url':config.get('site_url','')})
    except publication_safety.UnsafePublication as exc:raise PublicationError(str(exc)) from None
    public={'items':items,'activity':state}
    revision=hashlib.sha256(encode(public)).hexdigest()
    updated=(previous or {}).get('updated_at') if (previous or {}).get('revision')==revision else None
    updated=updated or timezone.now().isoformat()
    archives=[];files={}
    for offset in range(0,len(items),100):
        chunk=items[offset:offset+100];name=f'archive/part-{offset//100+1:05d}.json'
        body=encode({'schema_version':1,'items':chunk})
        files[name]=body;archives.append({'path':name,'count':len(chunk),'sha256':hashlib.sha256(body).hexdigest(),
            'first_at':chunk[0]['published_at'],'last_at':chunk[-1]['published_at']})
    latest={row['id']:row for row in items[-100:]}
    for row in [row for row in items if row['kind']!='agora'][-12:]:latest[row['id']]=row
    feed={'schema_version':1,'title':'Posthumous Media','revision':revision,'updated_at':updated,
        'site_url':config.get('site_url',''),'activity':state,'total':len(items),
        'counts':{kind:sum(i['kind']==kind for i in items) for kind in ['agora','deadtalk','deadcast']},
        'items':sorted(latest.values(),key=lambda row:(row['published_at'],row['id'])),'archives':archives,
        'scope':'Public Agora and completed production DeDTalk/Deadcast publications only. AI personas; generated writing.'}
    files['feed.json']=encode(feed);files['rss.xml']=rss(feed,items)
    return files,{'revision':revision,'updated_at':updated,'total':len(items),'counts':feed['counts']}


def social_fields(feed,row,public_records):
    """Derived public-only fields. No persona generation or private record lookup.

    Meta's message field is plain text; use this instead of HTML-encoded RSS
    descriptions. Originals, credits, timestamps, links and GUIDs stay intact.
    """
    authors=[row['author']] if row['kind']=='agora' else row['authors']
    names=' · '.join(person['name'] for person in authors)
    kind={'agora':'Agora','deadtalk':'DeDTalk','deadcast':'Deadcast'}[row['kind']]
    link=feed['site_url']+'#'+row['id']
    local=datetime.fromisoformat(row['published_at']).astimezone(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %I:%M %p %Z')
    lines=[kind+' · '+names,local]
    if row.get('title'):lines.append(row['title'])
    parent=public_records.get(row.get('reply_to'))
    reply_name=parent['author']['name'] if parent and parent['kind']=='agora' else ''
    reply_link=feed['site_url']+'#'+row['reply_to'] if row.get('reply_to') else ''
    if reply_link:lines.append('Replying to '+(reply_name or 'an earlier Agora post')+'\n'+reply_link)
    if row.get('addressed_to'):lines.append('Addressed to '+', '.join(person['name'] for person in row['addressed_to']))
    integrity=row.get('transcript_integrity',{})
    if integrity.get('status')=='incomplete':lines.append('Transcript integrity notice: '+integrity['notice'])
    body=row['body'];excerpted=len(body)>3500
    if excerpted:
        boundary=body.rfind(' ',0,3500)
        body=body[:boundary if boundary>=3000 else 3500].rstrip()+'…\n[Excerpt; complete original at the source link.]'
    message='\n'.join(lines)+'\n\n'+body+'\n\n'+link+'\n\nAI-assisted philosophical fiction · Posthumous Media'
    return {'guid':row['id'],'creator':names,'kind':kind,'published_local':local,'link':link,
        'reply_to_author':reply_name,'reply_to_link':reply_link,'facebook_message':message,'excerpted':excerpted}


def rss(feed, items):
    root=ET.Element('rss',version='2.0');channel=ET.SubElement(root,'channel')
    for key,value in [('title','Posthumous Media'),('link',feed['site_url']),('description',feed['scope']),
        ('lastBuildDate',format_datetime(datetime.fromisoformat(feed['updated_at'])))]:ET.SubElement(channel,key).text=value
    public_records={row['id']:row for row in items}
    for row in reversed(items[-100:]):
        item=ET.SubElement(channel,'item')
        title=row.get('title') or row['author']['name']+': '+row['body'][:100]
        for key,value in [('title',title),('link',feed['site_url']+'#'+row['id']),('guid',row['id']),
            ('description',html.escape(row['body'])),('pubDate',format_datetime(datetime.fromisoformat(row['published_at'])))]:
            ET.SubElement(item,key).text=value
        item.find('guid').set('isPermaLink','false')
        fields=social_fields(feed,row,public_records)
        ET.SubElement(item,'{'+DC+'}creator').text=fields['creator']
        ET.SubElement(item,'category').text=fields['kind']
        for name in ['published_local','reply_to_author','reply_to_link','facebook_message']:
            if fields[name]:ET.SubElement(item,'{'+STUDIO_RSS+'}'+name).text=fields[name]
    return ET.tostring(root,encoding='utf-8',xml_declaration=True)


def read_state():
    try:return json.loads((RUNTIME/'state.json').read_text())
    except (ValueError,OSError):return {}


def preview(destination, config=None):
    config=config or read_config();files,state=build_export(config,read_state())
    destination=Path(destination)
    for name,body in files.items():atomic_write(destination/name,body)
    return state


def _gh(path, *, method='GET', body=None, missing=False):
    command=['gh','api',path,'--method',method]
    if body is not None:command+=['--input','-']
    env={**os.environ,'GH_PROMPT_DISABLED':'1','GIT_TERMINAL_PROMPT':'0'};env.pop('GH_DEBUG',None)
    try:
        result=subprocess.run(command,input=json.dumps(body) if body is not None else None,
            capture_output=True,text=True,timeout=30,env=env)
    except (OSError,subprocess.TimeoutExpired) as exc:raise PublicationError('GitHub CLI is unavailable or timed out. Verify gh auth status locally.') from exc
    if result.returncode:
        if missing and '(HTTP 404)' in result.stderr:return None
        raise PublicationError('GitHub rejected the publication request. Verify repository access, network and gh auth status; saved local records are unchanged.')
    return json.loads(result.stdout) if result.stdout.strip() else {}


def blob_sha(body):
    return hashlib.sha1(b'blob '+str(len(body)).encode()+b'\0'+body).hexdigest()


def publish_files(repository, files, cancelled=lambda:None):
    """Atomic branch commit, with no force-push and no source working-tree access."""
    if not REPOSITORY.fullmatch(repository):raise PublicationError('Invalid repository.')
    if not files or any(not re.fullmatch(r'feed\.json|rss\.xml|archive/part-\d{5}\.json',name) for name in files):
        raise PublicationError('Only the public feed and archive files may be published.')
    try:publication_safety.require_safe(list(files.values()))
    except publication_safety.UnsafePublication as exc:raise PublicationError(str(exc)) from None
    base=f'repos/{repository}'
    ref=_gh(base+'/git/ref/heads/'+BRANCH,missing=True)
    parent=ref['object']['sha'] if ref else None
    if parent:
        commit=_gh(base+'/git/commits/'+parent)
        tree=_gh(base+'/git/trees/'+commit['tree']['sha']+'?recursive=1')
        remote={row['path']:row['sha'] for row in tree['tree'] if row['type']=='blob'}
        if remote=={name:blob_sha(body) for name,body in files.items()}:return {'changed':False,'commit':parent}
    cancelled()
    tree=_gh(base+'/git/trees',method='POST',body={'tree':[
        {'path':name,'mode':'100644','type':'blob','content':body.decode('utf-8')} for name,body in sorted(files.items())]})
    commit=_gh(base+'/git/commits',method='POST',body={'message':'Update public Studio feed','tree':tree['sha'],'parents':[parent] if parent else []})
    cancelled()
    if parent:
        _gh(base+'/git/refs/heads/'+BRANCH,method='PATCH',body={'sha':commit['sha'],'force':False})
    else:_gh(base+'/git/refs',method='POST',body={'ref':'refs/heads/'+BRANCH,'sha':commit['sha']})
    return {'changed':True,'commit':commit['sha']}


def publish_once():
    with host_lock('public-feed-publication',timeout=0):
        config=read_config()
        if not config.get('enabled'):return {'enabled':False,'changed':False}
        try:
            files,snapshot=build_export(config,read_state())
            # Keep a reviewable public-only preview even when the network is unavailable.
            for name,body in files.items():atomic_write(RUNTIME/'preview'/name,body)
            def cancelled():
                actual=read_config()
                if not actual.get('enabled') or actual['repository']!=config['repository']:
                    raise PublicationError('Public uploads were disabled or their destination changed before publication.')
            result=publish_files(config['repository'],files,cancelled=cancelled)
        except Exception as exc:
            state={**read_state(),'error':str(exc),'last_attempt_at':timezone.now().isoformat()}
            atomic_write(RUNTIME/'state.json',encode(state));raise
        state={**snapshot,**result,'enabled':True,'error':'','last_success_at':timezone.now().isoformat()}
        atomic_write(RUNTIME/'state.json',encode(state));return state


def unit_text():
    import sys
    def quote(value):return '"'+str(value).replace('\\','\\\\').replace('"','\\"').replace('%','%%')+'"'
    return '\n'.join(['[Unit]','Description=Posthumous Studio public feed publisher (no inference)','',
        '[Service]','Type=simple','WorkingDirectory='+str(settings.BASE_DIR).replace('%','%%'),
        'ExecStart='+quote(sys.executable)+' '+quote(settings.BASE_DIR/'manage.py')+' public_feed --watch',
        'Restart=on-failure','RestartSec=60','KillMode=control-group','TimeoutStopSec=40',
        'Nice=10','CPUQuota=20%','MemoryHigh=256M','MemoryMax=384M','TasksMax=16','NoNewPrivileges=yes','UMask=0077',''])


def service(action):
    """Only this named, explicitly installed Studio unit can be controlled."""
    if action not in ['start','stop','status','install']:raise PublicationError('Unknown publisher action.')
    if action=='install':
        path=Path.home()/'.config/systemd/user'/UNIT
        text=unit_text()
        if path.exists() and path.read_text()!=text:raise PublicationError('An existing publisher unit differs; inspect it before replacing it.')
        artifact=RUNTIME/UNIT
        atomic_write(artifact,text.encode())
        try:
            verified=subprocess.run(['systemd-analyze','--user','verify',str(artifact)],capture_output=True,text=True,timeout=15)
        except (OSError,subprocess.TimeoutExpired) as exc:raise PublicationError('The publisher unit could not be validated.') from exc
        if verified.returncode:raise PublicationError('The generated publisher unit did not pass systemd validation.')
        path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text)
        command=['systemctl','--user','daemon-reload']
    elif action=='status':command=['systemctl','--user','show',UNIT,'-p','ActiveState','--value']
    else:command=['systemctl','--user',action,UNIT]
    try:result=subprocess.run(command,capture_output=True,text=True,timeout=45)
    except (OSError,subprocess.TimeoutExpired) as exc:raise PublicationError('The owned publisher service could not be controlled.') from exc
    if result.returncode:raise PublicationError('The publisher service is unavailable. Install it explicitly with manage.py public_feed --install-service.')
    return result.stdout.strip()
