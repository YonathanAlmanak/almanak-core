from functools import wraps
from django.shortcuts import redirect
from .models import UserProfile


def role_required(minimum_role):
    """
    Restreint une vue aux utilisateurs ayant au moins le rôle donné.
    Hiérarchie : collaborateur < member < admin < superadmin
    (un rôle inconnu est traité comme collaborateur : fermé par défaut)
    """
    _hierarchy = {UserProfile.COLLABORATEUR: -1, UserProfile.MEMBER: 0,
                  UserProfile.ADMIN: 1, UserProfile.SUPERADMIN: 2}

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                from urllib.parse import quote
                return redirect('/connexion/?next=' + quote(request.get_full_path(), safe='/'))
            profile, _ = UserProfile.objects.get_or_create(user=request.user)
            if _hierarchy.get(profile.role, -1) < _hierarchy.get(minimum_role, 0):
                return redirect('/profil/')
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator
