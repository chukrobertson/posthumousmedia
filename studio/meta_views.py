"""Private owner controls. Tokens are accepted locally and never rendered back."""
from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect,render,get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET,require_POST

from studio.models import MetaPublication
from studio.phase_two_views import owner_only,_base
from studio.services import meta_publication as meta,public_feed
from studio.services.coordination import ResourceBusy


@require_GET
@never_cache
@owner_only
def page(request):
    data=_base();error='';example=None
    try:config=meta.config()
    except meta.MetaError as exc:config={};error=str(exc)
    try:example=meta.preview()
    except meta.MetaError as exc:error=error or str(exc)
    data.update(meta=config,meta_error=error,example=example,
        outbox=MetaPublication.objects.filter(page_id=meta.PAGE_ID).exclude(status='baseline').order_by('-id')[:40],
        baseline_count=MetaPublication.objects.filter(page_id=meta.PAGE_ID,status='baseline').count())
    return render(request,'studio/meta_publication.html',data)


@require_POST
@owner_only
@sensitive_post_parameters('page_token')
def control(request,action):
    try:
        if action=='connect':
            if request.META.get('REMOTE_ADDR') not in ['127.0.0.1','::1'] and not request.is_secure():
                return HttpResponseForbidden('Connect credentials through loopback or HTTPS only.')
            # The credential is never passed to a model, logger, shell, URL,
            # template or response, including when verification fails.
            meta.connect(request.POST.get('page_token',''))
            messages.success(request,'The Posthumous Media Page was verified. Posting is still paused; the credential stays on this computer.')
        elif action=='enable':
            if request.POST.get('authorization')!='yes':raise meta.MetaError('Authorize future public publications to the Posthumous Media Page first.')
            meta.enable();public_feed.service('start')
            messages.success(request,'Future-only Meta posting enabled. Existing public records form the baseline and will not be backfilled.')
        elif action=='pause':
            meta.pause();messages.success(request,'Future Meta sends paused. An in-flight request may already have reached Meta; its receipt is retained.')
        elif action in ['reconcile','skip']:
            row=get_object_or_404(MetaPublication,pk=request.POST.get('publication_id'),page_id=meta.PAGE_ID)
            if action=='reconcile':
                found=meta.reconcile(row.pk)
                messages.success(request,'The exact Page post was found and its receipt recorded.' if found else 'No unique exact match found. The attempt remains held; it was not resent.')
            else:
                if request.POST.get('acknowledgement')!='yes':raise meta.MetaError('Acknowledge that this item will not be sent or resent.')
                meta.skip(row.pk);messages.success(request,'This source was skipped permanently for this Page. Existing Page content was not changed.')
        else:raise meta.MetaError('Unknown Meta control.')
    except (meta.MetaError,public_feed.PublicationError,ResourceBusy) as exc:messages.error(request,str(exc))
    except Exception:
        # Never let a DEBUG exception page expose a credential-bearing POST.
        messages.error(request,'The Meta operation could not be completed. Posting state and receipts are retained; no credential details are displayed.')
    return redirect('meta_publication')
