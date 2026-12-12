"""Owner-readable activity desk. Reading never offers work or invokes inference."""
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from studio.models import GovernorConfig, MemoryOperation, Persona, StudioEntry, StudioProject
from studio.phase_two_views import owner_only, _base
from studio.services import activities, conservation, governor, memory_engine
from studio.services.coordination import ResourceBusy


@require_GET
@never_cache
@owner_only
def desk(request):
    data=_base()
    entries=StudioEntry.objects.filter(persona__in=conservation.production_personas()).select_related('persona','project','operation','generation')
    if request.GET.get('persona'):
        entries=entries.filter(persona_id=request.GET['persona']) if request.GET['persona'].isdigit() else entries.none()
    if request.GET.get('kind') in ['diary','reflect','envision','introspect','meditate','publish_talk','contribute','research_note']:
        entries=entries.filter(kind=request.GET['kind'])
    data.update(entries=Paginator(entries.order_by('-id'),20).get_page(request.GET.get('page')),
        projects=StudioProject.objects.filter(creator__in=conservation.production_personas()).select_related('creator').order_by('-id')[:30],
        personas=activities.eligible(),pending=MemoryOperation.objects.filter(kind=activities.KIND,
            persona__in=conservation.production_personas(),status__in=['queued','running','deferred','interrupted','failed']).select_related('persona').order_by('-id')[:30],
        selected_persona=request.GET.get('persona',''),selected_kind=request.GET.get('kind',''))
    return render(request,'studio/studio_desk.html',data)


@require_GET
@never_cache
@owner_only
def project(request,pk):
    item=get_object_or_404(StudioProject,pk=pk)
    data=_base();data.update(project=item,members=item.members.select_related('persona'),
        entries=item.entries.select_related('persona','operation').order_by('id'),
        sources=Paginator(item.sources.select_related('persona').order_by('id'),10).get_page(request.GET.get('page')))
    return render(request,'studio/studio_project.html',data)


@require_POST
@owner_only
def settings(request):
    cfg=governor.config();cfg.activities_enabled=request.POST.get('enabled')=='on'
    cfg.save(update_fields=['activities_enabled','updated_at'])
    governor.log('studio_controls','Owner '+('enabled' if cfg.activities_enabled else 'disabled')+' voluntary Studio choices; window authorization is unchanged.')
    return redirect('studio_desk')


@require_POST
@owner_only
def offer(request):
    persona=get_object_or_404(Persona,pk=request.POST.get('persona_id'))
    try:
        op=activities.opportunity(persona,autonomous=True)
        messages.success(request,f'Choice #{op.pk} queued. The persona may decline or do nothing; it runs only within an authorized window.')
    except (ValueError,ResourceBusy) as exc:messages.error(request,str(exc))
    return redirect('studio_desk')


@require_POST
@owner_only
def control(request,pk,action):
    op=get_object_or_404(MemoryOperation,pk=pk,kind=activities.KIND)
    try:
        if action=='cancel':memory_engine.cancel(op)
        elif action=='resume':activities.resume(op)
        else:return JsonResponse({'error':'Unknown action.'},status=400)
        messages.success(request,'Work updated. Existing output and history remain stored.')
    except (ValueError,ResourceBusy) as exc:messages.error(request,str(exc))
    return redirect('studio_desk')


@require_POST
@owner_only
def export(request,pk):
    item=get_object_or_404(StudioProject,pk=pk,generation__isnull=False)
    path=activities.export(item.generation_id)
    messages.success(request,'Markdown export saved.') if path else messages.error(request,'The database publication is safe; export could not be written yet.')
    return redirect('studio_project',pk=pk)
