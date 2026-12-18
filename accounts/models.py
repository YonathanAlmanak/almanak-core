from django.conf import settings
from django.db import models
from django.utils import timezone


class JetonConnexionCourriel(models.Model):
    """Jeton à usage unique (lien magique + code 6 chiffres) pour connexion sans mot de passe.

    Sécurité :
    - Ni le code à 6 chiffres ni le jeton du lien ne sont stockés en clair (uniquement leurs
      empreintes SHA-256 salées avec SECRET_KEY).
    - Valide 10 minutes, max 5 essais de code, invalidé dès la première utilisation.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="jetons_connexion_courriel",
    )
    email_envoye = models.EmailField(max_length=254)
    code_hash = models.CharField(max_length=64, db_index=True)
    jeton_hash = models.CharField(max_length=64, unique=True)
    next_url = models.CharField(max_length=300, blank=True, default="")
    garder_session = models.BooleanField(default=True)
    essais = models.PositiveSmallIntegerField(default=0)
    expire_le = models.DateTimeField(db_index=True)
    utilise_le = models.DateTimeField(null=True, blank=True)
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-cree_le"]
        verbose_name = "jeton de connexion par courriel"
        verbose_name_plural = "jetons de connexion par courriel"

    def est_valide(self) -> bool:
        return (
            self.utilise_le is None
            and self.essais < 5
            and self.expire_le > timezone.now()
            and self.user.is_active
        )

    def __str__(self):
        etat = "utilisé" if self.utilise_le else ("actif" if self.est_valide() else "expiré")
        return f"{self.user.username} ({etat}, expire {self.expire_le:%H:%M})"
