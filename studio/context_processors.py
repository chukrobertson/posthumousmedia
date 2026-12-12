from django.conf import settings

def governor_indicator(request):
    if not getattr(settings,'GOVERNOR_ENABLED',True):return {}
    from studio.services.governor import status
    data=status()
    return {'governor_compact':data}
