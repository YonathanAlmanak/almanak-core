from django.apps import AppConfig


class TerritoriesConfig(AppConfig):
    name = 'territories'

    def ready(self):
        from . import mur_voute  # noqa: F401  (signaux du Mur vers les voûtes)
