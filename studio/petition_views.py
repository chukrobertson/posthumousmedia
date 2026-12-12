"""Owner deliberation forms. Reading and correspondence never initiate inference."""
import uuid

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404,redirect,render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET,require_POST

from studio.models import Petition
from studio.phase_two_views import owner_only,_base
from studio.services import conservation,petitions
from studio.services.coordination import ResourceBusy


class DeliberationForm(forms.Form):
    action=forms.ChoiceField(choices=[(a,a) for a in sorted(petitions.OWNER_ACTIONS)])
    body=forms.CharField(max_length=10000,strip=False)
    expected_event=forms.IntegerField(min_value=1)
    request_key=forms.RegexField(r'^[a-f0-9]{32}$')
    attested=forms.BooleanField(required=False)


@require_GET
@never_cache
@owner_only
def desk(request):
    rows=Petition.objects.filter(persona__in=conservation.production_personas()).select_related('persona').prefetch_related('exchanges').order_by('-updated_at','-id')
    status=request.GET.get('status','')
    if status in dict(Petition._meta.get_field('status').choices):rows=rows.filter(status=status)
    return render(request,'studio/petitions.html',dict(_base(),petitions=Paginator(rows,20).get_page(request.GET.get('page')),
        selected_status=status,statuses=Petition._meta.get_field('status').choices))


@require_GET
@never_cache
@owner_only
def detail(request,pk):
    petition=get_object_or_404(Petition.objects.select_related('persona').prefetch_related('exchanges'),pk=pk)
    events=petition.exchanges.select_related('operation','encounter').prefetch_related('deliveries__operation')
    return render(request,'studio/petition.html',dict(_base(),petition=petition,exchanges=events,
        latest_event=petition.exchanges.last(),request_key=uuid.uuid4().hex))


@require_POST
@owner_only
def deliberate(request,pk):
    get_object_or_404(Petition,pk=pk)
    form=DeliberationForm(request.POST)
    if form.is_valid():
        try:
            petitions.owner_action(pk,owner_label=('Staff owner: '+request.user.get_username())[:200]
                if request.user.is_authenticated and request.user.is_staff else 'Studio owner (loopback)',**form.cleaned_data)
            messages.success(request,'Your response is conserved in the author’s private inbox. No inference or environmental change was executed.')
        except (ValueError,ResourceBusy) as exc:messages.error(request,str(exc))
    else:messages.error(request,'The response was not saved: '+form.errors.as_text())
    return redirect('petition_detail',pk=pk)
