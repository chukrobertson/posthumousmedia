"""Direct, owner-authorized Meta Page publication of the successful public export.

No inference, persona memory, arbitrary destination, HTTP retries or credential
export. Ambiguous POST outcomes stop publication until read-only reconciliation.
"""
import hashlib
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from studio.models import MetaPublication
from studio.services import public_feed as feed
from studio.services import publication_safety
from studio.services.coordination import host_lock

PAGE_ID='1420501751157628'
PAGE_NAME='Posthumous Media'
API='https://graph.facebook.com/v27.0/'
RUNTIME=settings.BASE_DIR/'ops/runtime/meta-publication'
GUID=re.compile(r'^(agora|work)-\d+$')


class MetaError(RuntimeError):pass


def config():
    try:
        value=json.loads((RUNTIME/'config.json').read_text())
        if value.get('page_id')!=PAGE_ID or type(value.get('enabled')) is not bool:raise ValueError()
        return value
    except FileNotFoundError:return {'page_id':PAGE_ID,'page_name':PAGE_NAME,'enabled':False,'connected':False}
    except (OSError,ValueError):raise MetaError('The local Meta configuration is invalid. Posting is disabled.')


def _write_config(value):
    RUNTIME.mkdir(parents=True,exist_ok=True);os.chmod(RUNTIME,0o700)
    feed.atomic_write(RUNTIME/'config.json',feed.encode(value))
    os.chmod(RUNTIME/'config.json',0o600)


def _token():
    path=RUNTIME/'page-token'
    try:
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)&0o077:
            raise MetaError('The Page credential must be a private, owner-only regular file.')
        value=path.read_text().strip()
        if not value or any(c.isspace() for c in value):raise ValueError()
        return value
    except (OSError,ValueError):raise MetaError('Connect a valid Page access token through the local owner form.')


def _api(method,path,*,token=None,params=None,payload=None):
    """Only fixed Meta paths; never expose token-bearing exception/response text."""
    if not re.fullmatch(r'(me|'+re.escape(PAGE_ID)+r'(?:/(?:feed|published_posts))?)',path):
        raise MetaError('This Meta endpoint is outside the configured Page scope.')
    credential=token or _token()
    if params and any(key.lower() in ['access_token','client_secret','password','api_key'] for key in params):
        raise MetaError('Credentials cannot be sent in Meta URL parameters.')
    if method=='POST':
        try:publication_safety.require_safe(payload,known_values=[*publication_safety.known_secrets(),credential])
        except publication_safety.UnsafePublication as exc:raise MetaError(str(exc)) from None
    try:
        with requests.Session() as session:
            session.trust_env=False
            response=session.request(method,API+path,headers={'Authorization':'Bearer '+credential},
                params=params,json=payload,timeout=(5,20),allow_redirects=False)
            try:value=response.json()
            except (ValueError,TypeError):raise MetaError('Meta did not return a confirmed JSON result.') from None
            if not 200<=response.status_code<300 or not isinstance(value,dict) or value.get('error'):
                code=value.get('error',{}).get('code') if isinstance(value,dict) and isinstance(value.get('error'),dict) else None
                raise MetaError('Meta rejected this request (HTTP '+str(response.status_code)+
                    (', code '+str(code) if type(code) is int else '')+'). Check Page authorization.')
            return value
    except requests.RequestException:
        raise MetaError('Meta communication ended without a confirmed result. Do not resend an unconfirmed publication.') from None


def connect(token):
    """Read-only validation. Owner supplies the token locally; no posts are made."""
    if not isinstance(token,str) or not token.strip() or len(token)>8192 or any(c.isspace() for c in token.strip()):
        raise MetaError('Enter a Page access token in the private owner form.')
    token=token.strip()
    identity=_api('GET','me',token=token,params={'fields':'id,name'})
    if identity.get('id')!=PAGE_ID:raise MetaError('This token does not identify the Posthumous Media Page. A user token or another Page token cannot be used.')
    with host_lock('meta-configuration',timeout=1):
        value=config();value.update(enabled=False,connected=False);_write_config(value)
        feed.atomic_write(RUNTIME/'page-token',token.encode());os.chmod(RUNTIME/'page-token',0o600)
        value.update(connected=True,page_name=identity.get('name') or PAGE_NAME,verified_at=timezone.now().isoformat())
        _write_config(value)
    return {k:v for k,v in value.items() if k!='token'}


def public_snapshot():
    """Read only the exact, successfully published public branch projection."""
    if not feed.read_config().get('enabled'):raise MetaError('The GitHub public publisher must be enabled first.')
    state=feed.read_state()
    try:
        public=json.loads((feed.RUNTIME/'preview/feed.json').read_bytes())
        if state.get('error') or state.get('revision')!=public['revision'] or not state.get('commit'):
            raise MetaError('Wait for a successful, matching public export before Meta publication.')
        if public.get('schema_version')!=1:raise ValueError()
        rows=[]
        for part in public['archives']:
            if not re.fullmatch(r'archive/part-\d{5}\.json',part['path']):raise ValueError()
            body=(feed.RUNTIME/'preview'/part['path']).read_bytes()
            if hashlib.sha256(body).hexdigest()!=part['sha256']:raise ValueError()
            rows+=json.loads(body)['items']
        if len(rows)!=public['total'] or len({r['id'] for r in rows})!=len(rows):raise ValueError()
        if hashlib.sha256(feed.encode({'items':rows,'activity':public['activity']})).hexdigest()!=public['revision']:raise ValueError()
        # Prevent a configuration edit or concurrently replaced preview from
        # sending a record linked to a different site/export.
        if feed.read_config().get('site_url')!=public['site_url']:raise ValueError()
        if any(not GUID.fullmatch(r['id']) or r['kind'] not in ['agora','deadtalk','deadcast'] for r in rows):raise ValueError()
        publication_safety.require_safe({'rows':rows,'site_url':public['site_url']})
        return public,rows
    except publication_safety.UnsafePublication as exc:raise MetaError(str(exc)) from None
    except (OSError,ValueError,KeyError,TypeError):raise MetaError('The successful public snapshot could not be verified; no Meta post was sent.') from None


def _save_source(public,row,records,status):
    fields=feed.social_fields(public,row,records)
    return MetaPublication.objects.get_or_create(page_id=PAGE_ID,source_guid=row['id'],defaults={
        'source_link':fields['link'],'source_published_at':datetime.fromisoformat(row['published_at']),
        'message':fields['facebook_message'],'status':status})


def enable():
    """Future-only baseline, shared by first enable and later resumes."""
    with host_lock('meta-publication',timeout=1),transaction.atomic():
        value=config()
        if value.get('enabled'):return value
        if not value.get('connected'):raise MetaError('Connect and verify the Posthumous Media Page first.')
        if _api('GET','me',params={'fields':'id,name'}).get('id')!=PAGE_ID:raise MetaError('Page authorization no longer matches the configured destination.')
        public,rows=public_snapshot();records={r['id']:r for r in rows}
        for row in rows:_save_source(public,row,records,'baseline')
        # Resuming does not backfill records prepared while publication was off.
        MetaPublication.objects.filter(page_id=PAGE_ID,status='queued').update(status='baseline',error='Not backfilled when future-only publication resumed.')
        value.update(enabled=True,enabled_at=timezone.now().isoformat(),baseline_revision=public['revision'])
        _write_config(value)
        return value


def pause():
    # A request already handed to Meta cannot be revoked. The publisher checks
    # this flag again before each subsequent POST, retaining every attempt.
    with host_lock('meta-configuration',timeout=1):
        value=config();value['enabled']=False;_write_config(value)
    return value


def preview():
    public,rows=public_snapshot()
    return feed.social_fields(public,rows[-1],{r['id']:r for r in rows}) if rows else None


def publish_pending():
    value=config()
    if not value.get('enabled'):return {'enabled':False}
    with host_lock('meta-publication',timeout=0):
        if not config().get('enabled'):return {'enabled':False}
        # A crash between POST and acknowledgement must never trigger a resend.
        MetaPublication.objects.filter(page_id=PAGE_ID,status='sending').update(status='uncertain',error='An earlier send has no durable acknowledgement. Reconcile before continuing.')
        if MetaPublication.objects.filter(page_id=PAGE_ID,status='uncertain').exists():return {'held':True}
        public,rows=public_snapshot();records={r['id']:r for r in rows}
        for row in rows:_save_source(public,row,records,'queued')
        published=[]
        for record in MetaPublication.objects.filter(page_id=PAGE_ID,status='queued').order_by('source_published_at','id')[:3]:
            if not config().get('enabled') or not feed.read_config().get('enabled'):break
            if record.source_guid not in records:
                record.status='skipped';record.error='This source is no longer in the current public export.'
                record.save(update_fields=['status','error']);continue
            current=feed.social_fields(public,records[record.source_guid],records)
            record.message=current['facebook_message'];record.source_link=current['link']
            # Persist this before network I/O. Uniqueness + the host lock cover
            # concurrent workers; ambiguous transport outcomes require review.
            record.status='sending';record.attempted_at=timezone.now();record.error=''
            record.save(update_fields=['status','attempted_at','error','message','source_link'])
            try:
                response=_api('POST',PAGE_ID+'/feed',payload={'message':record.message,'link':record.source_link,'published':True})
                identifier=response.get('id')
                if not isinstance(identifier,str) or not re.fullmatch(re.escape(PAGE_ID)+r'_\d+',identifier):
                    raise MetaError('Meta did not acknowledge this post with the expected Page post ID.')
                if MetaPublication.objects.filter(page_id=PAGE_ID,facebook_id=identifier).exclude(pk=record.pk).exists():
                    raise MetaError('This Facebook acknowledgement is already assigned to another source. Reconcile the attempt.')
                record.status='published';record.facebook_id=identifier;record.confirmed_at=timezone.now()
                record.save(update_fields=['status','facebook_id','confirmed_at'])
                published.append(record.source_guid)
            except Exception:
                # Even a local save failure after a successful HTTP response is
                # ambiguous. Never blindly retry, including after restarting.
                MetaPublication.objects.filter(pk=record.pk).update(status='uncertain',error='No durable, confirmed publication result. Use read-only reconciliation; automatic resending is disabled.')
                break
        return {'published':published,'held':MetaPublication.objects.filter(page_id=PAGE_ID,status='uncertain').exists()}


def reconcile(identifier):
    """Read-only match against exact saved message; absence never authorizes retry."""
    with host_lock('meta-publication',timeout=1):
        record=MetaPublication.objects.get(pk=identifier,page_id=PAGE_ID)
        if record.status not in ['sending','uncertain']:raise MetaError('Only an unconfirmed attempt needs reconciliation.')
        params={'fields':'id,message','limit':100};matches=[]
        for _ in range(5):
            result=_api('GET',PAGE_ID+'/published_posts',params=params)
            for row in result.get('data',[]):
                if row.get('message','').replace('\r\n','\n')==record.message.replace('\r\n','\n') and re.fullmatch(re.escape(PAGE_ID)+r'_\d+',str(row.get('id',''))):matches.append(row['id'])
            after=result.get('paging',{}).get('cursors',{}).get('after')
            if not result.get('paging',{}).get('next') or not isinstance(after,str):break
            params={**params,'after':after} # Never follow a token-bearing next URL.
        matches=list(dict.fromkeys(matches))
        if len(matches)==1:
            record.status='published';record.facebook_id=matches[0];record.confirmed_at=timezone.now();record.error=''
            record.save(update_fields=['status','facebook_id','confirmed_at','error'])
            return True
        record.error='No unique exact match was found. This item remains held and will not be resent automatically.'
        record.save(update_fields=['error']);return False


def skip(identifier):
    with host_lock('meta-publication',timeout=1):
        record=MetaPublication.objects.get(pk=identifier,page_id=PAGE_ID)
        if record.status not in ['uncertain','sending','queued']:raise MetaError('This publication cannot be skipped.')
        record.status='skipped';record.error='Owner chose not to send or resend this source.';record.save(update_fields=['status','error'])
