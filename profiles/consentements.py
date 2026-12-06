"""Gestion et traçabilité du consentement explicite de publication NeoVillage."""
from django.utils import timezone

from .models import (
    CONSENTEMENT_CARTE_TEXTE,
    CONSENTEMENT_CARTE_VERSION,
    CONSENTEMENT_PUBLICATION_TEXTE,
    CONSENTEMENT_PUBLICATION_VERSION,
    ConsentementPublication,
    UserProfile,
)


def formater_identite_consentement(user):
    """Construit l'empreinte lisible d'identité du membre au moment du consentement."""
    profile = getattr(user, "profile", None)
    if profile is None:
        profile = UserProfile.objects.filter(user=user).only("nom_artiste", "village").first()
    prenom = (
        (profile.nom_artiste.strip() if profile and profile.nom_artiste else "")
        or (user.first_name or "").strip()
        or user.username
    )
    courriel = (user.email or "").strip()
    if courriel:
        return f"{prenom} (@{user.username} · {courriel})"
    return f"{prenom} (@{user.username})"


def enregistrer_consentement_publication(
    user,
    *,
    accorde,
    source=ConsentementPublication.SOURCE_INSCRIPTION,
    version=CONSENTEMENT_PUBLICATION_VERSION,
    texte=CONSENTEMENT_PUBLICATION_TEXTE,
    created=None,
):
    """Ajoute une entrée immuable et horodatée au journal des consentements du membre."""
    return ConsentementPublication.objects.create(
        user=user,
        identite_membre=formater_identite_consentement(user)[:255],
        accorde=bool(accorde),
        version=version,
        texte_consentement=texte,
        source=source,
        created=created or timezone.now(),
    )


def dernier_consentement_publication(user):
    """Retourne la décision `neovillage-pub-v1` la plus récente enregistrée pour ce membre, ou None."""
    if not user or not user.is_authenticated:
        return None
    return (
        ConsentementPublication.objects.filter(
            user=user, version=CONSENTEMENT_PUBLICATION_VERSION
        )
        .order_by("-created", "-id")
        .first()
    )


def a_consentement_publication(user):
    """Vrai uniquement si le membre a explicitement accordé son consentement (jamais implicite)."""
    dernier = dernier_consentement_publication(user)
    return bool(dernier and dernier.accorde)


def enregistrer_consentement_carte(
    user,
    *,
    accorde,
    source=ConsentementPublication.SOURCE_FICHE_CARTE,
    created=None,
):
    """Journalise et met à jour l'autorisation explicite de géolocalisation village sur la carte NeoVillage."""
    horodatage = created or timezone.now()
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.consent_carte = bool(accorde)
    profile.consent_carte_le = horodatage
    profile.save(update_fields=["consent_carte", "consent_carte_le"])
    return enregistrer_consentement_publication(
        user,
        accorde=bool(accorde),
        source=source,
        version=CONSENTEMENT_CARTE_VERSION,
        texte=CONSENTEMENT_CARTE_TEXTE,
        created=horodatage,
    )


def dernier_consentement_carte(user):
    """Retourne la décision `neovillage-carte-v1` la plus récente enregistrée pour ce membre, ou None."""
    if not user or not user.is_authenticated:
        return None
    return (
        ConsentementPublication.objects.filter(
            user=user, version=CONSENTEMENT_CARTE_VERSION
        )
        .order_by("-created", "-id")
        .first()
    )
