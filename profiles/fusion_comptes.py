"""
Fusion de comptes (Q791, 06/12/26).

Une même personne peut se retrouver avec plusieurs comptes (compte d'origine,
compte du bêta transporté, compte d'essai). `fusionner_comptes` rattache tout ce
que possèdent les comptes sources au compte gardé, puis désactive les sources.

Rien n'est effacé : les comptes sources restent en base, désactivés. Leur
courriel est retiré (et noté dans le rapport) pour libérer l'adresse.
Une rangée qui heurterait une contrainte d'unicité (ex. : les deux comptes ont
répondu à la même question) reste sur le compte source et figure au rapport.
"""
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction

# Champs texte du profil recopiés seulement s'ils sont vides sur le compte gardé.
CHAMPS_PROFIL_IGNORES = {"id", "user", "role", "nc_username", "nc_server"}


class ErreurFusion(Exception):
    pass


def _deplacer_rangee(obj, champ, cible, rapport, etiquette):
    """Change obj.<champ> vers cible ; en cas de conflit d'unicité, on laisse."""
    try:
        with transaction.atomic():
            setattr(obj, champ, cible)
            obj.save(update_fields=[champ])
        rapport["deplaces"][etiquette] = rapport["deplaces"].get(etiquette, 0) + 1
    except IntegrityError:
        rapport["laisses"].append(f"{etiquette} #{obj.pk} (doublon chez le compte gardé)")


def _relations(instance):
    """Relations inverses (FK, O2O, M2M) qui pointent vers cette instance."""
    for rel in instance._meta.related_objects:
        if rel.get_accessor_name():
            yield rel


def _deplacer_relations(source, cible, rapport, exclure=()):
    for rel in _relations(source):
        modele = rel.related_model
        etiquette = f"{modele._meta.label}.{rel.field.name}"
        if (modele, rel.field.name) in exclure:
            continue
        if rel.many_to_many:
            # M2M défini sur un autre modèle (ex. : groupes d'un salon).
            for obj in modele.objects.filter(**{rel.field.name: source}):
                getattr(obj, rel.field.name).add(cible)
                getattr(obj, rel.field.name).remove(source)
                rapport["deplaces"][etiquette] = rapport["deplaces"].get(etiquette, 0) + 1
            continue
        if rel.one_to_one:
            obj = modele.objects.filter(**{rel.field.name: source}).first()
            if obj is None:
                continue
            if modele.objects.filter(**{rel.field.name: cible}).exists():
                rapport["laisses"].append(f"{etiquette} #{obj.pk} (le compte gardé en a déjà un)")
                continue
            _deplacer_rangee(obj, rel.field.name, cible, rapport, etiquette)
            continue
        for obj in modele.objects.filter(**{rel.field.name: source}):
            _deplacer_rangee(obj, rel.field.name, cible, rapport, etiquette)


def _fusionner_profils(source, cible, rapport):
    from profiles.models import UserProfile

    p_src = UserProfile.objects.filter(user=source).first()
    if p_src is None:
        return
    p_cib, _ = UserProfile.objects.get_or_create(user=cible)
    remplis = []
    for champ in p_src._meta.concrete_fields:
        nom = champ.name
        if nom in CHAMPS_PROFIL_IGNORES or champ.is_relation and not champ.many_to_one:
            continue
        val_src = getattr(p_src, champ.attname)
        val_cib = getattr(p_cib, champ.attname)
        if val_src not in (None, "", False) and val_cib in (None, "", False):
            if champ.many_to_one and val_src == cible.pk:
                continue  # ne pas devenir son propre parrain
            setattr(p_cib, champ.attname, val_src)
            remplis.append(nom)
    if remplis:
        p_cib.save()
        rapport["profil_complete"].extend(remplis)
    # Ce qui pointe vers le profil source (et non vers l'utilisateur).
    _deplacer_relations(p_src, p_cib, rapport)


def fusionner_comptes(id_garde, ids_sources, *, appliquer=False):
    """Renvoie un rapport. Sans `appliquer`, tout est annulé à la fin (essai à blanc)."""
    from profiles.models import UserProfile

    ids_sources = [i for i in ids_sources if i != id_garde]
    if not ids_sources:
        raise ErreurFusion("Aucun compte source distinct du compte gardé.")
    cible = User.objects.filter(pk=id_garde).first()
    if cible is None:
        raise ErreurFusion(f"Compte gardé introuvable : {id_garde}")
    sources = list(User.objects.filter(pk__in=ids_sources))
    if len(sources) != len(set(ids_sources)):
        raise ErreurFusion("Un des comptes sources est introuvable.")

    rapport = {
        "garde": f"{cible.username} (id {cible.pk})",
        "sources": [],
        "deplaces": {},
        "laisses": [],
        "profil_complete": [],
        "courriels_retires": [],
        "applique": appliquer,
    }

    with transaction.atomic():
        for src in sources:
            rapport["sources"].append(f"{src.username} (id {src.pk})")
            _fusionner_profils(src, cible, rapport)
            _deplacer_relations(src, cible, rapport, exclure={(UserProfile, "user")})
            cible.groups.add(*src.groups.all())
            cible.user_permissions.add(*src.user_permissions.all())
            for nom in ("first_name", "last_name"):
                if not getattr(cible, nom) and getattr(src, nom):
                    setattr(cible, nom, getattr(src, nom))
            if src.is_superuser or src.is_staff:
                cible.is_staff = cible.is_staff or src.is_staff
                cible.is_superuser = cible.is_superuser or src.is_superuser
            if src.email:
                rapport["courriels_retires"].append(f"{src.username} : {src.email}")
                src.email = ""
            src.is_active = False
            src.save()
        cible.save()
        if not appliquer:
            transaction.set_rollback(True)
    return rapport
