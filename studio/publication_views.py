"""Owner controls for public export; page reads never publish or infer."""
from django.contrib import messages
from django.shortcuts import redirect,render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET,require_POST
from studio.phase_two_views import owner_only,_base
from studio.services import public_feed


@require_GET
@never_cache
@owner_only
def page(request):
    data=_base()
    try:config=public_feed.read_config();error=''
    except public_feed.PublicationError as exc:config={};error=str(exc)
    try:unit=public_feed.service('status') or 'not installed'
    except public_feed.PublicationError:unit='not installed'
    data.update(publication=config,publication_state=public_feed.read_state(),publication_error=error,publisher_unit=unit)
    return render(request,'studio/publication.html',data)


@require_POST
@owner_only
def control(request,action):
    try:
        if action=='start':
            if request.POST.get('authorization')!='yes':raise public_feed.PublicationError('Authorize publication of the listed public records first.')
            repository=request.POST.get('repository','').strip()
            current=public_feed.read_config()
            since=current.get('since') if current.get('repository')==repository else None
            public_feed.configure(repository,True,since=since)
            public_feed.service('install');public_feed.service('start')
            messages.success(request,'The public publisher is running. Agora authorization and inference are unchanged.')
        elif action=='stop':
            current=public_feed.read_config()
            if current.get('repository'):public_feed.configure(current['repository'],False,since=current.get('since'))
            public_feed.service('stop')
            messages.success(request,'Future public uploads are disabled. Existing public publications remain on GitHub.')
        else:raise public_feed.PublicationError('Unknown publisher control.')
    except public_feed.PublicationError as exc:messages.error(request,str(exc))
    return redirect('public_feed_settings')
