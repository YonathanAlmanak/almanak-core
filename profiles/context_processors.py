from django.conf import settings

from .models import Notification, UserProfile


def user_profile(request):
    ui_simplifiee = bool(getattr(settings, 'MICRO_OUVERT_UI_SIMPLIFIEE', False))
    if request.user.is_authenticated:
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        nb_notifs = Notification.objects.filter(user=request.user, lu=False).count()
        from .comptes_atelier import demande_courriel
        return {
            'user_profile': profile,
            'nb_notifications': nb_notifs,
            'micro_ouvert_ui': ui_simplifiee,
            'demande_courriel': demande_courriel(request),
        }
    return {
        'user_profile': None,
        'nb_notifications': 0,
        'micro_ouvert_ui': ui_simplifiee,
    }
