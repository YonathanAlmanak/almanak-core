from django.apps import AppConfig


class ProfilesConfig(AppConfig):
    name = 'profiles'

    def ready(self):
        from . import medias_prives
        medias_prives.connecter_signaux_cycle_vie()
        from . import groupes_atelier  # noqa: F401  (les groupes de l'atelier suivent les rôles)
