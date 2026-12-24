"""Portabilité reproductible et sécurisée des données du bêta NeoVillage / Micro Ouvert.

Permet d'exporter les comptes, profils (« Qui suis-je? », village, photos), invitations,
chaînes de parrainage, questions et réponses Micro Ouvert (vidéo, audio, vignette, texte)
depuis l'environnement de staging (`test.neovillage.org`) vers une archive auto-contenue
(`.tar.gz`), de valider intégralement l'archive et le schéma cible sans rien modifier,
puis d'importer de façon idempotente vers l'environnement officiel le moment venu.

Garanties impératives :
- Les médias privés Micro Ouvert (`zone="micro_ouvert"`) restent strictement dans
  `settings.MICRO_OUVERT_ROOT`, hors du dossier public `/media/`.
- Les statuts de publication et de consentement (`publie`, `consent_profil`,
  `consent_accueil`) doivent être des booléens explicites : aucun contenu privé ne peut
  devenir public par défaut lors d'une migration.
- Protection contre la traversée de répertoire, vérification SHA-256 de chaque binaire,
  absence de doublons lors d'importations répétées et préservation des relations.
"""
import hashlib
import io
import json
import os
import re
import tarfile
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import (
    ConsentementPublication,
    Invitation,
    QuestionVedette,
    QuestionVillage,
    ReponseQDJ,
    ResonanceMicroOuvert,
    UserProfile,
)

SCHEMA_VERSION = "neovillage-beta-v1"
MIGRATIONS_REQUISES = (
    ("profiles", "0027_medias_prives_micro_ouvert"),
    ("profiles", "0028_neo_village_fiche_et_parrainage"),
    ("profiles", "0029_consentement_et_questions_village"),
    ("profiles", "0030_activation_et_import_c1"),
    ("profiles", "0031_super_admin_et_carte_neovillage"),
)


class ErreurPortabiliteBeta(ValueError):
    """Erreur bloquante de validation ou d'intégrité d'une archive bêta."""


def _dt_iso(dt):
    return dt.isoformat() if dt is not None else None


def _parse_dt(val):
    if not val:
        return None
    dt = parse_datetime(val)
    if dt is None:
        raise ErreurPortabiliteBeta(f"Date ISO invalide dans le manifeste : {val!r}")
    return dt


def _valider_chemin_relatif(rel_str):
    if not rel_str or not isinstance(rel_str, str):
        raise ErreurPortabiliteBeta("Chemin relatif de média vide ou invalide.")
    norm = rel_str.replace("\\", "/").lstrip("/")
    p = PurePosixPath(norm)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ErreurPortabiliteBeta(f"Chemin de média interdit (traversée détectée) : {rel_str!r}")
    return p.as_posix()


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_fichier(path):
    h = hashlib.sha256()
    taille = 0
    with open(path, "rb") as fh:
        while True:
            bloc = fh.read(65536)
            if not bloc:
                break
            h.update(bloc)
            taille += len(bloc)
    return h.hexdigest(), taille


def _ref_user(user):
    if user is None:
        return None
    return {
        "source_user_id": user.pk,
        "username": user.username,
        "email": (user.email or "").strip().lower(),
    }


def _decrire_fichier_champ(champ, zone, racine_attendue, fichiers_a_embarquer):
    if not champ or not champ.name:
        return None
    rel = _valider_chemin_relatif(champ.name)
    racine = Path(racine_attendue).resolve()
    cible = (racine / rel).resolve()
    if cible != racine and racine not in cible.parents:
        raise ErreurPortabiliteBeta(f"Fichier hors de sa racine de stockage ({zone}) : {rel}")
    if cible.is_symlink() or not cible.is_file():
        return None
    digest, taille = _sha256_fichier(cible)
    arcname = f"fichiers/{zone}/{rel}"
    fichiers_a_embarquer[arcname] = cible
    return {
        "zone": zone,
        "chemin_relatif": rel,
        "arcname": arcname,
        "sha256": digest,
        "taille": taille,
    }


def exporter_donnees_beta(chemin_archive, *, exclure_usernames=()):
    """Exporte les données du bêta dans une archive `.tar.gz` auto-contenue et vérifiable."""
    exclus = {u.strip() for u in exclure_usernames if u and u.strip()}
    chemin_sortie = Path(chemin_archive)
    chemin_sortie.parent.mkdir(parents=True, exist_ok=True)

    media_root = Path(settings.MEDIA_ROOT).resolve()
    micro_root = Path(settings.MICRO_OUVERT_ROOT).resolve()
    fichiers_a_embarquer = {}

    qs_users = (
        User.objects.exclude(username__in=exclus)
        .select_related("profile", "profile__parrain")
        .order_by("pk")
    )
    users_inclus_ids = set(qs_users.values_list("pk", flat=True))

    membres = []
    for u in qs_users:
        prof = getattr(u, "profile", None)
        parrain = prof.parrain if (prof and prof.parrain_id in users_inclus_ids) else None
        membres.append({
            "source_user_id": u.pk,
            "username": u.username,
            "email": u.email or "",
            "password": u.password,
            "first_name": u.first_name or "",
            "last_name": u.last_name or "",
            "is_active": bool(u.is_active),
            "date_joined": _dt_iso(u.date_joined),
            "last_login": _dt_iso(u.last_login),
            "profile": {
                "role": prof.role if prof else UserProfile.COLLABORATEUR,
                "parrain": _ref_user(parrain),
                "entente_acceptee_le": _dt_iso(prof.entente_acceptee_le) if prof else None,
                "nom_artiste": (prof.nom_artiste or "") if prof else "",
                "village": (prof.village or "") if prof else "",
                "lat": prof.lat if prof else None,
                "lon": prof.lon if prof else None,
                "consent_carte": bool(prof.consent_carte) if prof else False,
                "consent_carte_le": _dt_iso(prof.consent_carte_le) if prof else None,
                "bio_courte": (prof.bio_courte or "") if prof else "",
                "passions": (prof.passions or "") if prof else "",
                "experience": (prof.experience or "") if prof else "",
                "relations_cherchees": (prof.relations_cherchees or "") if prof else "",
                "offre_culturelle": (prof.offre_culturelle or "") if prof else "",
                "onboarding_etape": int(prof.onboarding_etape) if prof else 0,
                "casquettes": (prof.casquettes or "") if prof else "",
                "specialites": (prof.specialites or "") if prof else "",
                "engagements": list(prof.engagements or []) if prof else [],
                "liens": list(prof.liens or []) if prof else [],
                "photos_carrousel": list(prof.photos_carrousel or []) if prof else [],
                "carrousel_sources": list(prof.carrousel_sources or []) if prof else [],
                "peut_enseigner": (prof.peut_enseigner or "") if prof else "",
                "je_cherche": (prof.je_cherche or "") if prof else "",
                "derniere_activite": _dt_iso(prof.derniere_activite) if prof else None,
                "photo": _decrire_fichier_champ(prof.photo, "media", media_root, fichiers_a_embarquer) if prof else None,
                "photo_banniere": _decrire_fichier_champ(prof.photo_banniere, "media", media_root, fichiers_a_embarquer) if prof else None,
                "photo_action": _decrire_fichier_champ(prof.photo_action, "media", media_root, fichiers_a_embarquer) if prof else None,
            },
        })

    invitations = []
    qs_inv = (
        Invitation.objects.filter(parrain_id__in=users_inclus_ids)
        .select_related("parrain", "utilisee_par")
        .order_by("pk")
    )
    for inv in qs_inv:
        utilisee_par = inv.utilisee_par if inv.utilisee_par_id in users_inclus_ids else None
        invitations.append({
            "source_id": inv.pk,
            "jeton": inv.jeton,
            "parrain": _ref_user(inv.parrain),
            "prenom": inv.prenom,
            "nom_complet": inv.nom_complet or "",
            "village": inv.village or "",
            "courriel": inv.courriel or "",
            "mot_accueil": inv.mot_accueil or "",
            "created": _dt_iso(inv.created),
            "utilisee_par": _ref_user(utilisee_par),
            "utilisee_le": _dt_iso(inv.utilisee_le),
        })

    questions_vedettes = [
        {
            "question_id": qv.question_id,
            "question_texte": qv.question_texte,
            "active": bool(qv.active),
            "created": _dt_iso(qv.created),
        }
        for qv in QuestionVedette.objects.order_by("pk")
    ]

    reponses = []
    qs_rep = (
        ReponseQDJ.objects.filter(user_id__in=users_inclus_ids)
        .select_related("user")
        .order_by("pk")
    )
    reponses_inclues_ids = set()
    for rep in qs_rep:
        reponses_inclues_ids.add(rep.pk)
        reponses.append({
            "source_id": rep.pk,
            "user": _ref_user(rep.user),
            "question_id": rep.question_id,
            "question_texte": rep.question_texte,
            "corps": rep.corps or "",
            "citation": rep.citation or "",
            "duree_texte": rep.duree_texte or "",
            "signature_source": rep.signature_source or "",
            "source_id": rep.source_id or "",
            "source_meta": dict(rep.source_meta or {}),
            "publie": bool(rep.publie),
            "consent_profil": bool(rep.consent_profil),
            "consent_accueil": bool(rep.consent_accueil),
            "created": _dt_iso(rep.created),
            "audio": _decrire_fichier_champ(rep.audio, "micro_ouvert", micro_root, fichiers_a_embarquer),
            "video": _decrire_fichier_champ(rep.video, "micro_ouvert", micro_root, fichiers_a_embarquer),
            "thumbnail": _decrire_fichier_champ(rep.thumbnail, "micro_ouvert", micro_root, fichiers_a_embarquer),
        })

    resonances = []
    qs_res = (
        ResonanceMicroOuvert.objects.filter(
            user_id__in=users_inclus_ids,
            reponse_id__in=reponses_inclues_ids,
        )
        .select_related("user", "reponse", "reponse__user")
        .order_by("pk")
    )
    for res in qs_res:
        resonances.append({
            "user": _ref_user(res.user),
            "reponse_auteur": _ref_user(res.reponse.user),
            "question_id": res.reponse.question_id,
            "type": res.type,
            "created": _dt_iso(res.created),
        })

    consentements_pub = [
        {
            "user": _ref_user(cp.user),
            "identite_membre": cp.identite_membre,
            "accorde": bool(cp.accorde),
            "version": cp.version,
            "texte_consentement": cp.texte_consentement,
            "source": cp.source,
            "created": _dt_iso(cp.created),
        }
        for cp in ConsentementPublication.objects.filter(user_id__in=users_inclus_ids).select_related("user").order_by("pk")
    ]

    questions_village = [
        {
            "slug": qv.slug,
            "auteur": _ref_user(qv.auteur) if qv.auteur_id in users_inclus_ids else None,
            "texte": qv.texte,
            "phrase_cle": qv.phrase_cle or "",
            "contexte": qv.contexte or "",
            "amorces": qv.amorces or "",
            "porteur_nom": qv.porteur_nom or "",
            "porteur_village": qv.porteur_village or "",
            "source_phrase_cle": qv.source_phrase_cle,
            "publie": bool(qv.publie),
            "created": _dt_iso(qv.created),
        }
        for qv in QuestionVillage.objects.select_related("auteur").order_by("pk")
    ]

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": _dt_iso(timezone.now()),
        "migrations_requises": [f"{app}.{nom}" for app, nom in MIGRATIONS_REQUISES],
        "statistiques": {
            "membres": len(membres),
            "consentements_publication": len(consentements_pub),
            "invitations": len(invitations),
            "questions_village": len(questions_village),
            "questions_vedettes": len(questions_vedettes),
            "reponses_qdj": len(reponses),
            "resonances": len(resonances),
            "fichiers": len(fichiers_a_embarquer),
        },
        "membres": membres,
        "consentements_publication": consentements_pub,
        "invitations": invitations,
        "questions_village": questions_village,
        "questions_vedettes": questions_vedettes,
        "reponses_qdj": reponses,
        "resonances": resonances,
    }

    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    with tarfile.open(chemin_sortie, "w:gz") as tf:
        info_m = tarfile.TarInfo(name="manifest.json")
        info_m.size = len(manifest_bytes)
        tf.addfile(info_m, io.BytesIO(manifest_bytes))

        for arcname in sorted(fichiers_a_embarquer):
            tf.add(fichiers_a_embarquer[arcname], arcname=arcname, recursive=False)

    return manifest["statistiques"]


def _verifier_environnement_cible():
    """Vérifie que le schéma et les répertoires cibles sont prêts et isolés."""
    media_root = Path(settings.MEDIA_ROOT).resolve()
    micro_root = Path(settings.MICRO_OUVERT_ROOT).resolve()
    if media_root == micro_root or media_root in micro_root.parents or micro_root in media_root.parents:
        raise ErreurPortabiliteBeta(
            "MICRO_OUVERT_ROOT doit être strictement séparé de MEDIA_ROOT avant toute importation."
        )

    champ_bio = UserProfile._meta.get_field("bio_courte")
    if (champ_bio.max_length or 0) < 600:
        raise ErreurPortabiliteBeta(
            "Le modèle cible UserProfile.bio_courte a un max_length < 600 (migration 0028 requise)."
        )

    recorder = MigrationRecorder(connection)
    appliquees = recorder.applied_migrations()
    manquantes = [f"{app}.{nom}" for app, nom in MIGRATIONS_REQUISES if (app, nom) not in appliquees]
    if manquantes:
        raise ErreurPortabiliteBeta(
            "Migrations manquantes sur la base cible : " + ", ".join(manquantes)
        )


def valider_archive_beta(chemin_archive, *, verifier_cible=True):
    """Valide l'archive `.tar.gz`, les sommes SHA-256, les consentements et les références."""
    if verifier_cible:
        _verifier_environnement_cible()

    chemin = Path(chemin_archive)
    if not chemin.is_file():
        raise ErreurPortabiliteBeta(f"Archive introuvable : {chemin}")

    with tarfile.open(chemin, "r:gz") as tf:
        membres_tar = {}
        for m in tf.getmembers():
            nom = _valider_chemin_relatif(m.name)
            if m.issym() or m.islnk():
                raise ErreurPortabiliteBeta(f"Lien symbolique interdit dans l'archive : {nom}")
            membres_tar[nom] = m

        if "manifest.json" not in membres_tar:
            raise ErreurPortabiliteBeta("manifest.json absent de l'archive.")
        brut = tf.extractfile(membres_tar["manifest.json"]).read()
        try:
            manifest = json.loads(brut.decode("utf-8"))
        except Exception as exc:
            raise ErreurPortabiliteBeta(f"manifest.json illisible : {exc}") from exc

        if manifest.get("schema_version") != SCHEMA_VERSION:
            raise ErreurPortabiliteBeta(
                f"Version de schéma non prise en charge : {manifest.get('schema_version')!r}"
            )

        ids_membres = set()
        usernames_vus = set()
        fichiers_attendus = {}

        for m in manifest.get("membres", []):
            uid = m.get("source_user_id")
            uname = (m.get("username") or "").strip()
            if not uid or not uname:
                raise ErreurPortabiliteBeta("Membre sans source_user_id ou username.")
            if uid in ids_membres or uname.lower() in usernames_vus:
                raise ErreurPortabiliteBeta(f"Doublon interne dans l'archive pour le membre {uname!r}.")
            ids_membres.add(uid)
            usernames_vus.add(uname.lower())

            prof = m.get("profile") or {}
            if len(prof.get("bio_courte") or "") > 600:
                raise ErreurPortabiliteBeta(f"bio_courte > 600 caractères pour {uname!r}.")
            for cle_img in ("photo", "photo_banniere", "photo_action"):
                meta_f = prof.get(cle_img)
                if meta_f:
                    if meta_f.get("zone") != "media":
                        raise ErreurPortabiliteBeta(f"Zone invalide pour {cle_img} de {uname!r}.")
                    fichiers_attendus[meta_f["arcname"]] = meta_f

        # Vérifie que chaque parrain référencé existe dans l'archive
        for m in manifest.get("membres", []):
            parrain_ref = (m.get("profile") or {}).get("parrain")
            if parrain_ref and parrain_ref.get("source_user_id") not in ids_membres:
                raise ErreurPortabiliteBeta(
                    f"Parrain introuvable dans l'archive : {parrain_ref!r}"
                )

        jetons_vus = set()
        for inv in manifest.get("invitations", []):
            jeton = (inv.get("jeton") or "").strip()
            if not jeton or jeton in jetons_vus:
                raise ErreurPortabiliteBeta(f"Jeton d'invitation invalide ou dupliqué : {jeton!r}")
            jetons_vus.add(jeton)
            if (inv.get("parrain") or {}).get("source_user_id") not in ids_membres:
                raise ErreurPortabiliteBeta(f"Parrain d'invitation introuvable : {jeton!r}")
            up = inv.get("utilisee_par")
            if up and up.get("source_user_id") not in ids_membres:
                raise ErreurPortabiliteBeta(f"Invité utilisee_par introuvable : {jeton!r}")

        for rep in manifest.get("reponses_qdj", []):
            if (rep.get("user") or {}).get("source_user_id") not in ids_membres:
                raise ErreurPortabiliteBeta(f"Auteur ReponseQDJ introuvable : {rep.get('source_id')}")
            for champ_bool in ("publie", "consent_profil", "consent_accueil"):
                if not isinstance(rep.get(champ_bool), bool):
                    raise ErreurPortabiliteBeta(
                        f"Champ de visibilité/consentement {champ_bool!r} manquant ou non booléen "
                        f"sur ReponseQDJ {rep.get('source_id')}."
                    )
            for cle_m in ("audio", "video", "thumbnail"):
                meta_f = rep.get(cle_m)
                if meta_f:
                    if meta_f.get("zone") != "micro_ouvert":
                        raise ErreurPortabiliteBeta(
                            f"Média Micro Ouvert hors zone privée interdit ({cle_m})"
                        )
                    fichiers_attendus[meta_f["arcname"]] = meta_f

        # Vérifie l'existence et l'empreinte SHA-256 de chaque fichier binaire
        for arcname, meta_f in fichiers_attendus.items():
            arc_norm = _valider_chemin_relatif(arcname)
            rel_norm = _valider_chemin_relatif(meta_f.get("chemin_relatif", ""))
            prefixe_attendu = f"fichiers/{meta_f['zone']}/{rel_norm}"
            if arc_norm != prefixe_attendu:
                raise ErreurPortabiliteBeta(f"Incohérence de chemin d'archive : {arc_norm}")
            if arc_norm not in membres_tar:
                raise ErreurPortabiliteBeta(f"Fichier binaire manquant dans l'archive : {arc_norm}")
            contenu = tf.extractfile(membres_tar[arc_norm]).read()
            if len(contenu) != meta_f.get("taille") or _sha256_bytes(contenu) != meta_f.get("sha256"):
                raise ErreurPortabiliteBeta(f"Somme SHA-256 invalide pour {arc_norm}")

    return {
        "valide": True,
        "schema_version": manifest["schema_version"],
        "exported_at": manifest.get("exported_at"),
        "statistiques": manifest.get("statistiques", {}),
        "_manifest": manifest,
    }


def _allouer_username_cible(base_username):
    propre = re.sub(r"[^a-zA-Z0-9_.-]+", "-", base_username).strip("-")[:24] or "membre"
    candidat = propre
    suffixe = 2
    while User.objects.filter(username__iexact=candidat).exists():
        fin = f"-nv{suffixe}"
        candidat = f"{propre[: 30 - len(fin)]}{fin}"
        suffixe += 1
    return candidat


def _ecrire_binaire_verifie(tf, meta_f):
    """Restaure un fichier dans sa zone isolée (`media` ou `micro_ouvert`) de façon idempotente."""
    if not meta_f:
        return ""
    zone = meta_f["zone"]
    rel = _valider_chemin_relatif(meta_f["chemin_relatif"])
    racine = Path(settings.MICRO_OUVERT_ROOT if zone == "micro_ouvert" else settings.MEDIA_ROOT).resolve()
    cible = (racine / rel).resolve()
    if cible == racine or racine not in cible.parents:
        raise ErreurPortabiliteBeta(f"Chemin cible hors racine ({zone}) : {rel}")

    if cible.exists():
        if cible.is_symlink():
            raise ErreurPortabiliteBeta(f"Lien symbolique refusé sur la cible : {cible}")
        digest_existant, taille_existante = _sha256_fichier(cible)
        if digest_existant == meta_f["sha256"] and taille_existante == meta_f["taille"]:
            return rel
        # Conflit de nom avec contenu différent : préfixe déterministe par empreinte courte
        p = PurePosixPath(rel)
        rel = str(p.with_name(f"{p.stem}-{meta_f['sha256'][:10]}{p.suffix}"))
        cible = (racine / rel).resolve()
        if cible.exists():
            d2, t2 = _sha256_fichier(cible)
            if d2 == meta_f["sha256"] and t2 == meta_f["taille"]:
                return rel

    donnees = tf.extractfile(meta_f["arcname"]).read()
    if _sha256_bytes(donnees) != meta_f["sha256"]:
        raise ErreurPortabiliteBeta(f"Corruption détectée à l'extraction de {meta_f['arcname']}")

    cible.parent.mkdir(parents=True, exist_ok=True)
    tmp = cible.with_name(f".{cible.name}.tmp-{os.getpid()}")
    with open(tmp, "wb") as fh:
        fh.write(donnees)
    os.chmod(tmp, 0o640)
    os.replace(tmp, cible)
    return rel


def importer_donnees_beta(chemin_archive, *, valider_seulement=False):
    """Valide puis importe de manière idempotente une archive du bêta NeoVillage."""
    rapport_validation = valider_archive_beta(chemin_archive, verifier_cible=True)
    manifest = rapport_validation.pop("_manifest")
    if valider_seulement:
        return {"mode": "validation_seule", **rapport_validation}

    compteurs = {
        "membres_crees": 0,
        "membres_mis_a_jour": 0,
        "invitations_creees": 0,
        "invitations_mises_a_jour": 0,
        "reponses_creees": 0,
        "reponses_mises_a_jour": 0,
        "resonances_creees": 0,
        "fichiers_ecrits_ou_verifies": 0,
    }
    correspondance_users = {}  # source_user_id -> User cible

    with tarfile.open(chemin_archive, "r:gz") as tf, transaction.atomic():
        # Passe 1 : Comptes et profils (sans parrain)
        for m in manifest.get("membres", []):
            src_id = m["source_user_id"]
            email = (m.get("email") or "").strip()
            uname = m["username"].strip()

            user_cible = None
            if email:
                user_cible = User.objects.filter(email__iexact=email).first()
            if user_cible is None:
                candidat_uname = User.objects.filter(username__iexact=uname).first()
                if candidat_uname is not None:
                    email_existant = (candidat_uname.email or "").strip().lower()
                    if not email or not email_existant or email_existant == email.lower():
                        user_cible = candidat_uname

            if user_cible is None:
                uname_final = (
                    uname if not User.objects.filter(username__iexact=uname).exists()
                    else _allouer_username_cible(uname)
                )
                user_cible = User(
                    username=uname_final,
                    email=email,
                    password=m["password"],
                    first_name=m.get("first_name") or "",
                    last_name=m.get("last_name") or "",
                    is_active=bool(m.get("is_active", True)),
                )
                dj = _parse_dt(m.get("date_joined"))
                if dj:
                    user_cible.date_joined = dj
                user_cible.last_login = _parse_dt(m.get("last_login"))
                user_cible.save()
                compteurs["membres_crees"] += 1
            else:
                modifie = False
                if not user_cible.first_name and m.get("first_name"):
                    user_cible.first_name = m["first_name"]
                    modifie = True
                if not user_cible.last_name and m.get("last_name"):
                    user_cible.last_name = m["last_name"]
                    modifie = True
                if not user_cible.email and email:
                    user_cible.email = email
                    modifie = True
                if modifie:
                    user_cible.save()
                compteurs["membres_mis_a_jour"] += 1

            correspondance_users[src_id] = user_cible
            p_data = m.get("profile") or {}
            prof, _ = UserProfile.objects.get_or_create(user=user_cible)

            # Ne jamais rétrograder un admin/superadmin existant ni accorder admin depuis le bêta
            role_archive = p_data.get("role", UserProfile.COLLABORATEUR)
            if prof.role not in (UserProfile.ADMIN, UserProfile.SUPERADMIN):
                prof.role = (
                    UserProfile.MEMBER if role_archive == UserProfile.MEMBER else UserProfile.COLLABORATEUR
                )

            for champ_texte in (
                "nom_artiste", "village", "bio_courte", "passions", "experience",
                "relations_cherchees", "offre_culturelle", "casquettes", "specialites",
                "peut_enseigner", "je_cherche",
            ):
                val = p_data.get(champ_texte) or ""
                if val or not getattr(prof, champ_texte, ""):
                    setattr(prof, champ_texte, val)

            if p_data.get("lat") is not None and prof.lat is None:
                prof.lat = p_data["lat"]
            if p_data.get("lon") is not None and prof.lon is None:
                prof.lon = p_data["lon"]
            if "consent_carte" in p_data and not prof.consent_carte:
                if not isinstance(p_data["consent_carte"], bool):
                    raise ErreurPortabiliteBeta("consent_carte doit être un booléen explicite.")
                prof.consent_carte = p_data["consent_carte"]
                prof.consent_carte_le = _parse_dt(p_data.get("consent_carte_le"))
            prof.onboarding_etape = max(int(prof.onboarding_etape or 0), int(p_data.get("onboarding_etape") or 0))
            if p_data.get("entente_acceptee_le") and not prof.entente_acceptee_le:
                prof.entente_acceptee_le = _parse_dt(p_data["entente_acceptee_le"])
            if p_data.get("derniere_activite") and not prof.derniere_activite:
                prof.derniere_activite = _parse_dt(p_data["derniere_activite"])

            for champ_json in ("engagements", "liens", "photos_carrousel", "carrousel_sources"):
                val_j = p_data.get(champ_json)
                if val_j and not getattr(prof, champ_json):
                    setattr(prof, champ_json, val_j)

            for cle_img in ("photo", "photo_banniere", "photo_action"):
                meta_f = p_data.get(cle_img)
                if meta_f:
                    rel = _ecrire_binaire_verifie(tf, meta_f)
                    compteurs["fichiers_ecrits_ou_verifies"] += 1
                    if rel:
                        setattr(prof, cle_img, rel)

            prof.save()

        # Passe 2 : Relations de parrainage sur UserProfile
        for m in manifest.get("membres", []):
            parrain_ref = (m.get("profile") or {}).get("parrain")
            if not parrain_ref:
                continue
            user_cible = correspondance_users[m["source_user_id"]]
            parrain_cible = correspondance_users.get(parrain_ref["source_user_id"])
            if parrain_cible and parrain_cible.pk != user_cible.pk:
                prof = user_cible.profile
                if prof.parrain_id is None:
                    prof.parrain = parrain_cible
                    prof.save(update_fields=["parrain"])

        # Passe 3 : Invitations (dédupliquées par jeton unique)
        for inv_data in manifest.get("invitations", []):
            parrain_cible = correspondance_users[inv_data["parrain"]["source_user_id"]]
            up_ref = inv_data.get("utilisee_par")
            up_cible = correspondance_users.get(up_ref["source_user_id"]) if up_ref else None
            # Évite tout conflit OneToOneField si l'utilisateur cible avait déjà une autre invitation liée
            if up_cible and Invitation.objects.filter(utilisee_par=up_cible).exclude(jeton=inv_data["jeton"]).exists():
                up_cible = None

            valeurs_inv = {
                "parrain": parrain_cible,
                "prenom": inv_data["prenom"],
                "nom_complet": inv_data.get("nom_complet") or "",
                "village": inv_data.get("village") or "",
                "courriel": inv_data.get("courriel") or "",
                "mot_accueil": inv_data.get("mot_accueil") or "",
                "utilisee_par": up_cible,
                "utilisee_le": _parse_dt(inv_data.get("utilisee_le")),
            }
            created_dt = _parse_dt(inv_data.get("created"))
            if created_dt:
                valeurs_inv["created"] = created_dt

            _, cree = Invitation.objects.update_or_create(
                jeton=inv_data["jeton"],
                defaults=valeurs_inv,
            )
            if cree:
                compteurs["invitations_creees"] += 1
            else:
                compteurs["invitations_mises_a_jour"] += 1

        # Passe 4 : Consentements explicites de publication et questions citoyennes
        for cp_data in manifest.get("consentements_publication", []):
            u_cp = correspondance_users.get((cp_data.get("user") or {}).get("source_user_id"))
            if not u_cp:
                continue
            created_cp = _parse_dt(cp_data.get("created")) or timezone.now()
            ConsentementPublication.objects.get_or_create(
                user=u_cp,
                version=cp_data.get("version") or "neovillage-pub-v1",
                accorde=bool(cp_data["accorde"]),
                created=created_cp,
                defaults={
                    "identite_membre": cp_data.get("identite_membre") or u_cp.username,
                    "texte_consentement": cp_data.get("texte_consentement") or "",
                    "source": cp_data.get("source") or ConsentementPublication.SOURCE_INSCRIPTION,
                },
            )

        for qcit in manifest.get("questions_village", []):
            auteur_ref = qcit.get("auteur")
            auteur_cible = correspondance_users.get(auteur_ref["source_user_id"]) if auteur_ref else None
            QuestionVillage.objects.update_or_create(
                slug=qcit["slug"],
                defaults={
                    "auteur": auteur_cible,
                    "texte": qcit["texte"],
                    "phrase_cle": qcit.get("phrase_cle") or "",
                    "contexte": qcit.get("contexte") or "",
                    "amorces": qcit.get("amorces") or "",
                    "porteur_nom": qcit.get("porteur_nom") or "",
                    "porteur_village": qcit.get("porteur_village") or "",
                    "source_phrase_cle": qcit.get("source_phrase_cle") or QuestionVillage.SOURCE_AUCUNE,
                    "publie": bool(qcit.get("publie", True)),
                    "created": _parse_dt(qcit.get("created")) or timezone.now(),
                },
            )

        # Passe 4b : Questions vedettes
        for qv_data in manifest.get("questions_vedettes", []):
            QuestionVedette.objects.get_or_create(
                question_id=qv_data.get("question_id") or "",
                question_texte=qv_data["question_texte"],
                defaults={
                    "active": bool(qv_data.get("active", False)),
                    "created": _parse_dt(qv_data.get("created")) or timezone.now(),
                },
            )

        # Passe 5 : Contributions Micro Ouvert (stockage privé MICRO_OUVERT_ROOT + consentements exacts)
        for rep_data in manifest.get("reponses_qdj", []):
            auteur_cible = correspondance_users[rep_data["user"]["source_user_id"]]
            chemins_medias = {}
            for cle_m in ("audio", "video", "thumbnail"):
                meta_f = rep_data.get(cle_m)
                if meta_f:
                    chemins_medias[cle_m] = _ecrire_binaire_verifie(tf, meta_f)
                    compteurs["fichiers_ecrits_ou_verifies"] += 1
                else:
                    chemins_medias[cle_m] = ""

            valeurs_rep = {
                "question_texte": rep_data["question_texte"],
                "corps": rep_data.get("corps") or "",
                "citation": rep_data.get("citation") or "",
                "duree_texte": rep_data.get("duree_texte") or "",
                "signature_source": rep_data.get("signature_source") or "",
                "source_id": rep_data.get("source_id") or "",
                "source_meta": dict(rep_data.get("source_meta") or {}),
                "publie": bool(rep_data["publie"]),
                "consent_profil": bool(rep_data["consent_profil"]),
                "consent_accueil": bool(rep_data["consent_accueil"]),
                "audio": chemins_medias["audio"],
                "video": chemins_medias["video"],
                "thumbnail": chemins_medias["thumbnail"],
            }
            created_rep = _parse_dt(rep_data.get("created"))
            if created_rep:
                valeurs_rep["created"] = created_rep

            _, cree = ReponseQDJ.objects.update_or_create(
                user=auteur_cible,
                question_id=rep_data["question_id"],
                defaults=valeurs_rep,
            )
            if cree:
                compteurs["reponses_creees"] += 1
            else:
                compteurs["reponses_mises_a_jour"] += 1

        # Passe 6 : Résonances Micro Ouvert
        for res_data in manifest.get("resonances", []):
            u_res = correspondance_users.get(res_data["user"]["source_user_id"])
            auteur_rep = correspondance_users.get(res_data["reponse_auteur"]["source_user_id"])
            if not u_res or not auteur_rep:
                continue
            rep_obj = ReponseQDJ.objects.filter(
                user=auteur_rep,
                question_id=res_data["question_id"],
            ).first()
            if not rep_obj:
                continue
            _, cree = ResonanceMicroOuvert.objects.update_or_create(
                user=u_res,
                reponse=rep_obj,
                defaults={
                    "type": res_data.get("type") or "resonance",
                    "created": _parse_dt(res_data.get("created")) or timezone.now(),
                },
            )
            if cree:
                compteurs["resonances_creees"] += 1

    return {"mode": "importation", **rapport_validation, "compteurs": compteurs}
