from django.apps import AppConfig


class ProfilesConfig(AppConfig):
    name = 'profiles'

    def ready(self):
        from . import medias_prives
        medias_prives.connecter_signaux_cycle_vie()
