import base64
import json
import re
import secrets
import urllib.parse
import urllib.request
from datetime import datetime, date
from pathlib import Path
from django.contrib import admin
from django.urls import path
from config.geocodage import api_municipalites, api_reverse_geo
from django.shortcuts import render, redirect
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.conf import settings
from django.conf.urls.static import static
from accounts.auth import (
    ConnexionView, DeconnexionView, MotDePasseOublieView, MotDePasseEnvoyeView,
    NouveauMotDePasseView, MotDePasseChangeView,
    temp_pass_valide, lien_reinitialisation, trouver_comptes,
)
from accounts.session_api import api_session
from accounts.connexion_magique import (
    connexion_magique_lien,
    demander_connexion_magique,
    verifier_code_connexion,
)
from territories.views import (
    revue, revue_tri, revue_decider, revue_valider, api_importer, api_semaine, api_a_trier, api_decisions,
)
from profiles.views import (
    profil, voutes, reglages, onboarding, profil_public,
    pionniers, mixer, messages, conversation, api_envoyer_message,
    questions, repondre_qdj, merci_qdj,
    notifications, api_notifs_lues,
    api_vouch, api_unvouch, api_vouch_masquer, vouch_media,
    api_fete, api_fete_epingler, api_fetes_du_jour,
    api_photo_upload, api_photo_action_upload, api_banniere_upload,
    api_carrousel_photo_upload, api_carrousel_photo_supprimer,
    api_voute_lire, api_voute_init, api_voute_brief, api_voute_debrief,
    api_voute_toutdoux, api_voute_escalier, api_voute_habitudes,
    api_calendrier,
    mes_droits, api_exporter_profil,
    api_portraits, bienvenue,
    api_micro_ouvert_accueil, api_micro_ouvert_consent, api_audio_upload,
    api_micro_cartes, api_micro_reagir, api_micro_pepite, micro_ouvert_media,
)
from profiles.collaborateurs import (
    inviter, cercle_accueil, cercle_accueil_media,
    rejoindre_collaborateur, bienvenue_collaborateur, salon, offre,
    deposer, retirer_depot, fichier_depot, depot_page, depot_decider,
    approuver_offre, contributions, contributions_decider, api_contributions,
)
from profiles.pwa import (
    manifest_webmanifest, service_worker, apple_touch_icon, offline_page,
)
from profiles.inscription import inscription
from profiles.activation_c1 import activer_profil
from profiles.questions_village import mettre_question_en_vedette, poser_question_village
from profiles.carte_neovillage import api_carte_neovillage, carte_neovillage
from profiles.toile import api_passion_moi_aussi, api_toile, toile_page
from profiles.alma_accueil import api_alma_accueil, api_alma_lead, api_alma_statut
from profiles.portrait_relais import (
    api_portrait_admin,
    api_portrait_admin_media,
    api_portrait_entretien,
    api_portrait_lieu,
    api_portrait_media,
    api_portrait_photo,
    api_portrait_reponse,
    api_portrait_terminer,
    portrait_page,
)
from profiles.accueil_alma import accueil_alma_page, api_accueil_alma_etape, telecharger_voute_zip
from territories.revue_site import (
    api_revue_commentaire_detail,
    api_revue_commentaires,
    api_revue_media,
    boite_revue_site,
)
from territories.sources_views import (
    api_catalogue,
    super_admin_contenu_action,
    super_admin_source_action,
    super_admin_source_ajouter,
    super_admin_sources,
    super_admin_sources_sync_tout,
)
from profiles.comptes_atelier import mon_courriel
from territories.mur_views import (
    mur_commentaire_supprimer,
    mur_commenter,
    mur_suivre,
    mur_media,
    mur_personnel_action,
    mur_personnel_commentaire_supprimer,
    mur_personnel_commenter,
    mur_personnel_publier,
    mur_personnel_reagir,
    mur_pionniers,
    mur_publication_action,
    mur_publier,
    mur_reagir,
    super_admin_mur_action,
)
from profiles.nc_connecter import api_nc_connecter_init, api_nc_connecter_poll, api_nc_proxy
from profiles.rituel import api_rituel, rituel_page
from profiles.talk import creer_salon, proposer_appel, api_salons_talk
from profiles.calendrier import (
    calendrier, proposer_evenement, detail_evenement,
    moderer_evenement, file_moderation, export_ical, api_calendrier_communaute,
    calendrier_media,
)
from profiles.super_admin import (
    tableau_comptes,
    detail_membre,
    action_membre,
    gestion_invitations,
    journal_audit,
)

DATA             = Path("/opt/almanak/data")
APPROUVES        = DATA / "evenements.json"
BRUTS            = DATA / "evenements_bruts.json"
TOKEN_FILE       = DATA / ".admin_token"
REGISTRE_BIDOO   = DATA / "registre_bidoo.json"
BABILLARD_FILE   = DATA / "babillard.json"
QDJ_FILE         = DATA / "question_du_jour.json"
NEXTCLOUD_BASE   = "https://atelier.neovillage.org"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _lire_json(chemin, defaut=None):
    if chemin.exists():
        return json.loads(chemin.read_text(encoding="utf-8"))
    return defaut if defaut is not None else {}


def _ecrire_json(chemin, data):
    chemin.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _cors(response):
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Headers"] = "X-Admin-Token, Content-Type"
    return response


def _verifier_token(request):
    token_attendu = TOKEN_FILE.read_text().strip() if TOKEN_FILE.exists() else ""
    token_recu = request.headers.get("X-Admin-Token", "")
    return token_attendu and token_recu == token_attendu


def _nc_bot_auth():
    from config.nextcloud import lire_acces_bot
    return lire_acces_bot()


def _nc_creer_utilisateur(username, password, display_name="", email=""):
    from config.nextcloud import creer_utilisateur
    return creer_utilisateur(username, password, display_name, email)


# ── Pages ─────────────────────────────────────────────────────────────────────

def home(request):
    ui_simplifiee = bool(getattr(settings, "MICRO_OUVERT_UI_SIMPLIFIEE", False))
    if request.user.is_authenticated and not (ui_simplifiee and request.GET.get("accueil") == "1"):
        return redirect("/profil/")
    if ui_simplifiee:
        return render(request, "home.html", {"vedette": None, "evenements": ()})
    from profiles.models import UserProfile, Evenement
    from django.utils.timezone import now as _now
    vedette = UserProfile.objects.filter(est_en_vedette=True).select_related("user").first()
    evenements = Evenement.objects.filter(date_debut__gte=_now().date()).order_by("date_debut")[:4]
    return render(request, "home.html", {"vedette": vedette, "evenements": evenements})


GLYPHES = ['∅', '|', '∧', '✕', '⊏', '⋈']
CTX_BASE = {"glyphes": GLYPHES}

# Code Bidoo : 6 positions en 2 groupes de 3 (Lot · Unité), base 6
# num ∈ [1, 46 656]  (6^6)
def _bidoo_num(p1, p2, p3, p4, p5, p6):
    return p1*7776 + p2*1296 + p3*216 + p4*36 + p5*6 + p6 + 1


def _promouvoir_collaborateur(request, profile, registre, entree):
    """Le collaborateur devient pionnier : Bidoo consommé, rôle member, voûte complétée, CRM à jour."""
    from profiles.models import UserProfile
    from config.nextcloud import VouteAdapter
    from config.twenty import synchroniser_pionnier
    user = request.user
    entree["utilise"] = True
    entree["nc_username"] = profile.nc_username or user.username
    entree["temp_pass"] = ""
    _ecrire_json(REGISTRE_BIDOO, registre)

    profile.role = UserProfile.MEMBER
    profile.save(update_fields=["role"])
    if profile.nc_username and VouteAdapter(profile).creer_structure(
            prenom=user.first_name or user.username):
        profile.voute_initialisee = True
        profile.save(update_fields=["voute_initialisee"])
    synchroniser_pionnier(user)
    from django.contrib import messages as flash
    flash.success(request, "Ton Bidoo est reconnu : te voilà pionnier ! Ta voûte s'est agrandie.")
    return redirect("/profil/")


def rejoindre(request):
    if request.method == "GET":
        return render(request, "rejoindre.html", CTX_BASE)

    def _int_pos(key):
        try:
            v = int(request.POST.get(key, ""))
            return v if 0 <= v <= 5 else None
        except (ValueError, TypeError):
            return None

    etape = request.POST.get("etape", "1")

    # ── Étape 1 : vérifier le code Bidoo ─────────────────────────────────────
    if etape == "1":
        p1, p2, p3 = _int_pos("p1"), _int_pos("p2"), _int_pos("p3")
        p4, p5, p6 = _int_pos("p4"), _int_pos("p5"), _int_pos("p6")

        def err1(msg):
            return render(request, "rejoindre.html", {**CTX_BASE, "erreur": msg})

        if any(x is None for x in [p1, p2, p3, p4, p5, p6]):
            return err1("Code Bidoo incomplet — sélectionne les 6 glyphes.")

        num = _bidoo_num(p1, p2, p3, p4, p5, p6)

        if not REGISTRE_BIDOO.exists():
            return err1("Registre introuvable — contacter l'administrateur.")
        registre = _lire_json(REGISTRE_BIDOO, {"emis": []})
        entree = next((b for b in registre.get("emis", []) if int(b["virga"]) == num), None)

        if not entree:
            return err1("Ce code Bidoo ne correspond à aucun Bidoo émis.")
        if entree.get("utilise"):
            return err1("Ce Bidoo a déjà été utilisé pour créer un compte.")

        return render(request, "rejoindre.html", {
            **CTX_BASE,
            "prenom":    entree.get("prenom", ""),
            "bidoo_num": num,
        })

    # ── Étape 2 : créer le compte ─────────────────────────────────────────────
    bidoo_num_str = request.POST.get("bidoo_num", "")
    username  = request.POST.get("username", "").strip()
    password  = request.POST.get("password", "").strip()
    email     = request.POST.get("email", "").strip()
    temp_pass = request.POST.get("temp_pass", "").strip()

    try:
        num = int(bidoo_num_str)
        assert 1 <= num <= 46656
    except Exception:
        return render(request, "rejoindre.html", {**CTX_BASE, "erreur": "Session expirée. Recommence depuis le début."})

    if not REGISTRE_BIDOO.exists():
        return render(request, "rejoindre.html", {**CTX_BASE, "erreur": "Registre introuvable."})
    registre = _lire_json(REGISTRE_BIDOO, {"emis": []})
    entree = next((b for b in registre.get("emis", []) if int(b["virga"]) == num), None)

    prenom = entree.get("prenom", "") if entree else ""
    ctx2 = {**CTX_BASE, "prenom": prenom, "bidoo_num": num,
            "username": username, "email": email}

    def err2(msg):
        return render(request, "rejoindre.html", {**ctx2, "erreur": msg})

    if not entree:
        return err2("Bidoo introuvable. Recommence depuis le début.")
    if entree.get("utilise"):
        return err2("Ce Bidoo a déjà été utilisé.")
    if not temp_pass_valide(entree.get("temp_pass", ""), temp_pass):
        return err2("Mot de passe temporaire incorrect. Vérifie-le sur le livret remis avec ton Bidoo.")

    # ── Passage à pionnier (30/11/26) : un collaborateur connecté reçoit son Bidoo.
    # Même compte, même voûte, même historique : rien ne se perd.
    if request.user.is_authenticated:
        from profiles.models import UserProfile
        profile = UserProfile.objects.filter(user=request.user).first()
        if profile and profile.is_collaborateur():
            return _promouvoir_collaborateur(request, profile, registre, entree)
    if not re.match(r"^[a-zA-Z0-9_\-]{3,30}$", username):
        return err2("Nom d'utilisateur : 3 à 30 caractères, lettres, chiffres, tirets et underscores.")
    if len(password) < 10:
        return err2("Le nouveau mot de passe doit avoir au moins 10 caractères.")
    if User.objects.filter(username__iexact=username).exists():
        return err2("Ce nom d'utilisateur est déjà pris.")
    if email and User.objects.filter(email__iexact=email).exists():
        return err2("Ce courriel est déjà lié à un autre compte. Connecte-toi, ou utilise « Mot de passe oublié ? ».")

    # Créer le compte Nextcloud avec un mot de passe aléatoire (le pionnier ne le voit jamais)
    nc_password = secrets.token_urlsafe(32)
    ok, msg = _nc_creer_utilisateur(username=username, password=nc_password,
                                    display_name=prenom or username, email=email)
    if not ok:
        if "already" in msg.lower() or "exist" in msg.lower():
            return err2("Ce nom d'utilisateur est déjà pris.")
        return err2(f"Erreur lors de la création du compte : {msg}")

    # Marquer le Bidoo utilisé
    entree["utilise"]     = True
    entree["nc_username"] = username
    entree["temp_pass"]   = ""
    _ecrire_json(REGISTRE_BIDOO, registre)

    # Créer le compte Django et connecter le pionnier directement
    from profiles.models import UserProfile
    from profiles.views import notifier_nouveau_pionnier
    from config.nextcloud import VouteAdapter
    django_user = User.objects.create_user(
        username=username, email=email,
        password=password,
        first_name=prenom or username,
    )
    profile, _ = UserProfile.objects.get_or_create(user=django_user)
    profile.nc_username = username
    profile.nc_server   = "atelier.neovillage.org"
    profile.save()

    # Provisionner la voûte via VouteAdapter (méthode canonique — crée les _Contexte.md)
    voute_ok = VouteAdapter(profile).creer_structure(prenom=prenom or username)
    if voute_ok:
        profile.voute_initialisee = True
        profile.save(update_fields=["voute_initialisee"])
    notifier_nouveau_pionnier(django_user)
    from config.twenty import synchroniser_pionnier, EN_COURS
    synchroniser_pionnier(django_user, EN_COURS)
    auth_login(request, django_user, backend="accounts.auth.NomOuCourrielBackend")
    return redirect("/onboarding/?etape=1")


# ── API événements ────────────────────────────────────────────────────────────

def api_evenements(request):
    return _cors(JsonResponse(_lire_json(APPROUVES, {"evenements": [], "nb_evenements": 0})))


def api_evenements_bruts(request):
    if not _verifier_token(request):
        return _cors(JsonResponse({"erreur": "Non autorisé"}, status=403))
    return _cors(JsonResponse(_lire_json(BRUTS, {"evenements": []})))


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def api_approuver(request, event_id):
    if request.method == "OPTIONS":
        return _cors(JsonResponse({}))
    if not _verifier_token(request):
        return _cors(JsonResponse({"erreur": "Non autorisé"}, status=403))
    bruts    = _lire_json(BRUTS, {"evenements": []})
    approuves = _lire_json(APPROUVES, {"evenements": []})
    cible    = next((e for e in bruts["evenements"] if e.get("id") == event_id), None)
    if not cible:
        return _cors(JsonResponse({"erreur": "Introuvable"}, status=404))
    bruts["evenements"] = [e for e in bruts["evenements"] if e.get("id") != event_id]
    cible["statut"] = "approuve"
    approuves["evenements"].append(cible)
    approuves["nb_evenements"] = len(approuves["evenements"])
    bruts["nb_evenements"] = len(bruts["evenements"])
    _ecrire_json(BRUTS, bruts)
    _ecrire_json(APPROUVES, approuves)
    return _cors(JsonResponse({"ok": True, "id": event_id}))


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def api_rejeter(request, event_id):
    if request.method == "OPTIONS":
        return _cors(JsonResponse({}))
    if not _verifier_token(request):
        return _cors(JsonResponse({"erreur": "Non autorisé"}, status=403))
    bruts = _lire_json(BRUTS, {"evenements": []})
    bruts["evenements"] = [e for e in bruts["evenements"] if e.get("id") != event_id]
    bruts["nb_evenements"] = len(bruts["evenements"])
    _ecrire_json(BRUTS, bruts)
    return _cors(JsonResponse({"ok": True, "id": event_id}))


# ── API Babillard ─────────────────────────────────────────────────────────────

@login_required
def api_babillard(request):
    if request.method == "GET":
        data = _lire_json(BABILLARD_FILE, {"posts": []})
        return JsonResponse(data)
    if request.method == "POST":
        try:
            body = json.loads(request.body)
            texte = body.get("texte", "").strip()[:600]
        except Exception:
            return JsonResponse({"erreur": "JSON invalide"}, status=400)
        if not texte:
            return JsonResponse({"erreur": "Texte vide"}, status=400)
        data = _lire_json(BABILLARD_FILE, {"posts": []})
        post = {
            "id": secrets.token_hex(6),
            "auteur": request.user.username,
            "auteur_display": request.user.first_name or request.user.username,
            "texte": texte,
            "date": datetime.utcnow().isoformat() + "Z",
        }
        data["posts"].insert(0, post)
        data["posts"] = data["posts"][:200]
        _ecrire_json(BABILLARD_FILE, data)
        # Notifier les autres membres
        from profiles.models import Notification
        nom_display = request.user.first_name or request.user.username
        extrait = texte[:80] + ("…" if len(texte) > 80 else "")
        autres = User.objects.exclude(pk=request.user.pk).filter(is_active=True)
        Notification.objects.bulk_create([
            Notification(
                user=u, type=Notification.BABILLARD,
                texte=f"{nom_display} sur le babillard : « {extrait} »",
                lien="/profil/#widget-babillard",
            )
            for u in autres
        ])
        return JsonResponse({"ok": True, "post": post})
    return JsonResponse({"erreur": "Méthode non supportée"}, status=405)


# ── API Question du jour ──────────────────────────────────────────────────────

@login_required
def api_question_du_jour(request):
    data = _lire_json(QDJ_FILE, {"question": "", "date": "", "reponses": []})
    aujourd_hui = date.today().isoformat()
    if data.get("date") != aujourd_hui:
        data = {"question": data.get("question", ""), "date": data.get("date", ""), "reponses": []}
    return JsonResponse(data)


@login_required
@require_http_methods(["POST"])
def api_question_repondre(request):
    try:
        body = json.loads(request.body)
        texte = body.get("texte", "").strip()[:600]
    except Exception:
        return JsonResponse({"erreur": "JSON invalide"}, status=400)
    if not texte:
        return JsonResponse({"erreur": "Texte vide"}, status=400)
    data = _lire_json(QDJ_FILE, {"question": "", "date": "", "reponses": []})
    if any(r["auteur"] == request.user.username for r in data.get("reponses", [])):
        return JsonResponse({"erreur": "Déjà répondu aujourd'hui"}, status=400)
    reponse = {
        "auteur": request.user.username,
        "auteur_display": request.user.first_name or request.user.username,
        "texte": texte,
        "date": datetime.utcnow().isoformat() + "Z",
    }
    data.setdefault("reponses", []).append(reponse)
    _ecrire_json(QDJ_FILE, data)
    return JsonResponse({"ok": True})


@require_http_methods(["POST"])
def api_verifier_temp_pass(request):
    try:
        body = json.loads(request.body)
        bidoo_num = int(body.get("bidoo_num", 0))
        temp_pass = body.get("temp_pass", "").strip()
    except Exception:
        return JsonResponse({"ok": False})
    if not temp_pass or not REGISTRE_BIDOO.exists():
        return JsonResponse({"ok": False})
    registre = _lire_json(REGISTRE_BIDOO, {"emis": []})
    entree = next((b for b in registre.get("emis", []) if int(b["virga"]) == bidoo_num), None)
    if not entree or entree.get("utilise"):
        return JsonResponse({"ok": False})
    return JsonResponse({"ok": temp_pass_valide(entree.get("temp_pass", ""), temp_pass)})


# ── Admin Bidoo ───────────────────────────────────────────────────────────────

GLYPHES_BIDOO = ['∅', '|', '∧', '✕', '⊏', '⋈']


def _bidoo_vers_glyphes(num):
    n = num - 1
    p = [n//7776, (n%7776)//1296, (n%1296)//216, (n%216)//36, (n%36)//6, n%6]
    lot   = ''.join(GLYPHES_BIDOO[x] for x in p[:3])
    unite = ''.join(GLYPHES_BIDOO[x] for x in p[3:])
    return f"{lot} · {unite}"


_ALPHABET_TEMP = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # ni 0/O, ni 1/I/L


def _nouveau_temp_pass():
    """Ex. « K7QM-P2XD » : facile à recopier depuis le livret, insensible à la casse."""
    car = [secrets.choice(_ALPHABET_TEMP) for _ in range(8)]
    return "".join(car[:4]) + "-" + "".join(car[4:])


def _prochain_bidoo(registre):
    utilises = {int(b["virga"]) for b in registre.get("emis", [])}
    for n in range(1, 46657):
        if n not in utilises:
            return n
    return None


def _enrichir_bidoo(b):
    return {**b, "code": _bidoo_vers_glyphes(int(b["virga"]))}


def admin_bidoo(request):
    auteur = request.session.get("admin_bidoo_ok", False)
    flash = erreur = erreur_auth = lien_mdp = None

    if request.method == "POST":
        action = request.POST.get("action", "")

        if action == "auth":
            token_saisi = request.POST.get("token", "").strip()
            token_attendu = TOKEN_FILE.read_text().strip() if TOKEN_FILE.exists() else ""
            if token_saisi and token_saisi == token_attendu:
                request.session["admin_bidoo_ok"] = True
                auteur = True
            else:
                erreur_auth = "Token incorrect."

        elif action == "creer" and auteur:
            prenom = request.POST.get("prenom", "").strip()[:40]

            def _int_p(key):
                try:
                    v = int(request.POST.get(key, ""))
                    return v if 0 <= v <= 5 else None
                except (ValueError, TypeError):
                    return None

            ps = [_int_p(f"p{i}") for i in range(1, 7)]

            if not prenom:
                erreur = "Le prénom est requis."
            elif any(x is None for x in ps):
                erreur = "Sélectionne les 6 glyphes du Bidoo."
            else:
                p1, p2, p3, p4, p5, p6 = ps
                num = _bidoo_num(p1, p2, p3, p4, p5, p6)
                registre = _lire_json(REGISTRE_BIDOO, {"emis": []})
                deja = any(int(b["virga"]) == num for b in registre.get("emis", []))
                if deja:
                    erreur = f"Le code {_bidoo_vers_glyphes(num)} est déjà attribué."
                else:
                    temp = _nouveau_temp_pass()
                    registre["emis"].append({"virga": num, "prenom": prenom, "temp_pass": temp, "utilise": False})
                    _ecrire_json(REGISTRE_BIDOO, registre)
                    flash = f"Bidoo créé pour {prenom} · Code : {_bidoo_vers_glyphes(num)} · Temp : {temp}"

        elif action == "lien_mdp" and auteur:
            comptes = trouver_comptes(request.POST.get("identifiant", ""))
            if not comptes:
                erreur = "Aucun compte actif avec ce nom d'utilisateur ou ce courriel."
            else:
                u = comptes[0]
                lien_mdp = {"username": u.username, "prenom": u.first_name,
                            "lien": lien_reinitialisation(request, u)}

    registre = _lire_json(REGISTRE_BIDOO, {"emis": []})
    tous = [_enrichir_bidoo(b) for b in registre.get("emis", [])]
    libres = [b for b in tous if not b.get("utilise")]
    utilises = [b for b in tous if b.get("utilise")]

    return render(request, "admin_bidoo.html", {
        "auteur": auteur,
        "libres": libres,
        "utilises": utilises,
        "nb_total": len(tous),
        "nb_libres": len(libres),
        "nb_utilises": len(utilises),
        "flash": flash,
        "erreur": erreur,
        "erreur_auth": erreur_auth,
        "lien_mdp": lien_mdp,
    })


urlpatterns = [
    # PWA Micro Ouvert (manifest, service worker sécurisé, icône iOS racine, page hors-ligne)
    path("manifest.webmanifest", manifest_webmanifest, name="pwa_manifest"),
    path("sw.js", service_worker, name="pwa_sw"),
    path("apple-touch-icon.png", apple_touch_icon, name="pwa_apple_touch_icon"),
    path("apple-touch-icon-precomposed.png", apple_touch_icon),
    path("offline/", offline_page, name="pwa_offline"),
    path("admin/", admin.site.urls),
    path("admin-bidoo/", admin_bidoo, name="admin_bidoo"),
    path("super-admin/", tableau_comptes, name="super_admin_tableau"),
    path("super-admin/membres/<int:user_id>/", detail_membre, name="super_admin_membre"),
    path("super-admin/membres/<int:user_id>/action/", action_membre, name="super_admin_action_membre"),
    path("super-admin/invitations/", gestion_invitations, name="super_admin_invitations"),
    path("super-admin/journal/", journal_audit, name="super_admin_journal"),
    path("", home, name="home"),
    path("rejoindre/", rejoindre, name="rejoindre"),
    path("rejoindre/verifier-temp-pass/", api_verifier_temp_pass),
    # Chantier collaborateur (30/11/26)
    path("rejoindre/collaborateur/<str:jeton>/", rejoindre_collaborateur, name="rejoindre_collaborateur"),
    path("inviter/", inviter, name="inviter"),
    path("inviter/cercle/<str:jeton>/", cercle_accueil, name="cercle_accueil"),
    path("inviter/cercle/<str:jeton>/media/<int:pk>/<str:kind>/", cercle_accueil_media, name="cercle_accueil_media"),
    path("bienvenue-collaborateur/", bienvenue_collaborateur, name="bienvenue_collaborateur"),
    path("parvis/", salon, name="parvis"),
    path("parvis/<slug:slug>/", salon, name="salon"),
    path("salon/creer/", creer_salon, name="creer_salon"),
    path("appel/<str:username>/", proposer_appel, name="proposer_appel"),
    path("api/talk/salons/", api_salons_talk, name="api_salons_talk"),
    path("offre/", offre, name="offre"),
    path("depot/", deposer, name="deposer"),
    path("depot/<int:pk>/", depot_page, name="depot_page"),
    path("depot/<int:pk>/decider/", depot_decider, name="depot_decider"),
    path("depot/<int:pk>/retirer/", retirer_depot, name="retirer_depot"),
    path("depot/fichier/<int:pk>/", fichier_depot, name="fichier_depot"),
    path("offre/<int:pk>/approuver/", approuver_offre, name="approuver_offre"),
    path("revue/contributions/", contributions, name="revue_contributions"),
    path("revue/contributions/<int:pk>/decider/", contributions_decider, name="contributions_decider"),
    path("api/contributions/", api_contributions),
    path("connexion/", ConnexionView.as_view(), name="connexion"),
    path("connexion/magique/demander/", demander_connexion_magique, name="connexion_magique_demander"),
    path("connexion/code/", verifier_code_connexion, name="connexion_code"),
    path("connexion/magique/<str:jeton>/", connexion_magique_lien, name="connexion_magique_lien"),
    path("inscription/", inscription, name="inscription"),
    path("inscription/<str:jeton>/", inscription, name="inscription_invitation"),
    path("activer-profil/<str:jeton>/", activer_profil, name="activer_profil"),
    path("connexion/mot-de-passe-oublie/", MotDePasseOublieView.as_view(), name="mdp_oublie"),
    path("connexion/mot-de-passe-oublie/envoye/", MotDePasseEnvoyeView.as_view(), name="mdp_envoye"),
    path("connexion/nouveau-mot-de-passe/<uidb64>/<token>/", NouveauMotDePasseView.as_view(), name="mdp_nouveau"),
    path("connexion/mot-de-passe-change/", MotDePasseChangeView.as_view(), name="mdp_termine"),
    path("deconnexion/", DeconnexionView.as_view(), name="deconnexion"),
    path("profil/", profil, name="profil"),
    path("atelier/", profil, name="atelier"),
    # Le Mur interne des pionniers parrainés (V1 Mon Almanak)
    path("mur/", mur_pionniers, name="mur"),
    path("mur/publier/", mur_publier, name="mur_publier"),
    path("mur/<int:pk>/reagir/", mur_reagir, name="mur_reagir"),
    path("mur/<int:pk>/commenter/", mur_commenter, name="mur_commenter"),
    path("mur/<int:pk>/suivre/", mur_suivre, name="mur_suivre"),
    path("mur/commentaire/<int:pk>/supprimer/", mur_commentaire_supprimer, name="mur_commentaire_supprimer"),
    path("mur/<int:pk>/action/", mur_publication_action, name="mur_publication_action"),
    path("mur/media/<int:pk>/", mur_media, name="mur_media"),
    path("onboarding/", onboarding, name="onboarding"),
    path("accueil-alma/", accueil_alma_page, name="accueil_alma"),
    path("accueil-alma/voute.zip", telecharger_voute_zip, name="accueil_alma_voute_zip"),
    path("api/alma/accueil-guide/", api_accueil_alma_etape, name="api_accueil_alma_etape"),
    path("pionniers/", pionniers, name="pionniers"),
    path("toile/", toile_page, name="toile_page"),
    path("api/toile/", api_toile, name="api_toile"),
    path("api/passion/moi-aussi/", api_passion_moi_aussi, name="api_passion_moi_aussi"),
    path("mixer/", mixer, name="mixer"),
    path("messages/", messages, name="messages"),
    path("messages/<str:username>/", conversation, name="conversation"),
    path("api/messages/<str:username>/envoyer/", api_envoyer_message),
    path("questions/", questions, name="questions"),
    path("questions/poser/", poser_question_village, name="poser_question_village"),
    path("questions/<slug:slug>/vedette/", mettre_question_en_vedette, name="mettre_question_en_vedette"),
    path("questions/repondre/", repondre_qdj, name="repondre_qdj"),
    path("questions/merci/", merci_qdj, name="merci_qdj"),
    path("notifications/", notifications, name="notifications"),
    path("api/notifications/lues/", api_notifs_lues),
    path("api/vouch/<str:username>/", api_vouch, name="api_vouch"),
    path("api/unvouch/<str:username>/", api_unvouch, name="api_unvouch"),
    path("api/vouch/<int:pk>/masquer/", api_vouch_masquer, name="api_vouch_masquer"),
    path("api/vouch/<int:pk>/media/<str:kind>/", vouch_media, name="vouch_media"),
    path("api/fete/mot/<int:pk>/epingler/", api_fete_epingler, name="api_fete_epingler"),
    path("api/fete/<str:username>/", api_fete, name="api_fete"),
    path("api/fetes-du-jour/", api_fetes_du_jour, name="api_fetes_du_jour"),
    path("p/<str:username>/", profil_public, name="profil_public"),
    path("p/<str:username>/publier/", mur_personnel_publier, name="mur_personnel_publier"),
    path("p/<str:username>/pub/<int:pk>/action/", mur_personnel_action, name="mur_personnel_action"),
    path("p/<str:username>/pub/<int:pk>/reagir/", mur_personnel_reagir, name="mur_personnel_reagir"),
    path("p/<str:username>/pub/<int:pk>/commenter/", mur_personnel_commenter, name="mur_personnel_commenter"),
    path("p/<str:username>/commentaire/<int:pk>/supprimer/", mur_personnel_commentaire_supprimer, name="mur_personnel_commentaire_supprimer"),
    path("voutes/", voutes, name="voutes"),
    path("reglages/", reglages, name="reglages"),
    path("api/profil/photo/", api_photo_upload),
    path("api/profil/photo-action/", api_photo_action_upload),
    path("api/profil/banniere/", api_banniere_upload),
    path("api/profil/carrousel/photo/", api_carrousel_photo_upload),
    path("api/profil/carrousel/photo/<int:index>/supprimer/", api_carrousel_photo_supprimer),
    # Souveraineté & droits
    path("mes-droits/", mes_droits, name="mes_droits"),
    path("mon-courriel/", mon_courriel, name="mon_courriel"),
    path("api/profil/exporter/", api_exporter_profil, name="api_exporter_profil"),
    # Rituel quotidien (Briefing du matin & Debrief du soir)
    path("rituel/", rituel_page, name="rituel"),
    path("api/rituel/", api_rituel, name="api_rituel"),
    # API Login Flow v2 — clé dans l'appareil (29/12/26)
    path("api/nc/connecter/init/", api_nc_connecter_init, name="api_nc_connecter_init"),
    path("api/nc/connecter/poll/", api_nc_connecter_poll, name="api_nc_connecter_poll"),
    path("api/nc/proxy/", api_nc_proxy, name="api_nc_proxy"),
    # API Voûte
    path("api/voute/", api_voute_lire),
    path("api/voute/init/", api_voute_init),
    path("api/voute/brief/", api_voute_brief),
    path("api/voute/debrief/", api_voute_debrief),
    path("api/voute/toutdoux/", api_voute_toutdoux),
    path("api/voute/escalier/", api_voute_escalier),
    path("api/voute/habitudes/", api_voute_habitudes),
    path("api/calendrier/", api_calendrier),
    # Calendrier communautaire
    path("calendrier/", calendrier, name="calendrier"),
    path("calendrier/proposer/", proposer_evenement, name="proposer_evenement"),
    path("calendrier/moderation/", file_moderation, name="file_moderation"),
    path("calendrier/<int:pk>/", detail_evenement, name="detail_evenement"),
    path("calendrier/<int:pk>/moderer/", moderer_evenement, name="moderer_evenement"),
    path("calendrier/<int:pk>/photo/", calendrier_media, name="calendrier_media"),
    path("calendrier.ics", export_ical, name="export_ical"),
    path("api/calendrier/communaute/", api_calendrier_communaute, name="api_calendrier_communaute"),
    # API Portraits & Carte interactive NeoVillage
    path("carte/", carte_neovillage, name="carte_neovillage"),
    path("api/carte/", api_carte_neovillage, name="api_carte_neovillage"),
    path("api/portraits/", api_portraits),
    # Médias privés Micro Ouvert (diffusion contrôlée par permissions)
    path("micro-ouvert/media/<int:rep_id>/<str:kind>/", micro_ouvert_media, name="micro_ouvert_media"),
    # API Micro Ouvert
    path("api/micro-ouvert/accueil/", api_micro_ouvert_accueil),
    path("api/micro-ouvert/consent/<str:question_id>/", api_micro_ouvert_consent),
    path("api/micro-ouvert/audio/", api_audio_upload),
    path("api/micro-ouvert/cartes/", api_micro_cartes, name="api_micro_cartes"),
    path("api/micro-ouvert/reagir/", api_micro_reagir, name="api_micro_reagir"),
    path("api/micro-ouvert/<int:pk>/pepite/", api_micro_pepite, name="api_micro_pepite"),
    # Autocomplétion municipalités & géolocalisation
    path("api/municipalites/", api_municipalites),
    path("api/geo/reverse/", api_reverse_geo, name="api_reverse_geo"),
    # Bienvenue (fin d'onboarding)
    path("bienvenue/", bienvenue, name="bienvenue"),
    # API événements
    path("revue/", revue, name="revue"),
    path("revue/tri/", revue_tri, name="revue_tri"),
    path("revue/<int:pk>/decider/", revue_decider, name="revue_decider"),
    path("api/revue/decisions/", api_decisions),
    path("revue/valider/", revue_valider, name="revue_valider"),
    path("api/revue/importer/", api_importer),
    path("api/revue/a-trier/", api_a_trier),
    path("api/revue/semaine/<str:semaine>/", api_semaine),
    # Revue & annotations en temps réel sur neovillage.org (bêta-testeurs + éditeurs)
    path("revue-site/", boite_revue_site, name="boite_revue_site"),
    path("api/revue-site/commentaires/", api_revue_commentaires, name="api_revue_commentaires"),
    path("api/revue-site/commentaires/<int:pk>/", api_revue_commentaire_detail, name="api_revue_commentaire_detail"),
    path("api/revue-site/media/<int:pk>/<str:kind>/", api_revue_media, name="api_revue_media"),
    # Sources de veille & catalogue public en direct (Super Admin + neovillage.org)
    path("super-admin/sources/", super_admin_sources, name="super_admin_sources"),
    path("super-admin/sources/ajouter/", super_admin_source_ajouter, name="super_admin_source_ajouter"),
    path("super-admin/sources/synchroniser-tout/", super_admin_sources_sync_tout, name="super_admin_sources_sync_tout"),
    path("super-admin/sources/<int:pk>/action/", super_admin_source_action, name="super_admin_source_action"),
    path("super-admin/sources/contenu/<int:pk>/action/", super_admin_contenu_action, name="super_admin_contenu_action"),
    path("super-admin/sources/mur/<int:pk>/action/", super_admin_mur_action, name="super_admin_mur_action"),
    path("api/catalogue/", api_catalogue, name="api_catalogue"),

    path("api/evenements/", api_evenements),
    path("api/evenements/bruts/", api_evenements_bruts),
    path("api/evenements/approuver/<str:event_id>/", api_approuver),
    path("api/evenements/rejeter/<str:event_id>/", api_rejeter),
    # API Babillard
    path("api/babillard/", api_babillard),
    # API Question du jour
    path("api/question-du-jour/", api_question_du_jour),
    path("api/question-du-jour/repondre/", api_question_repondre),
    # API Session (neovillage.org ↔ almanak.neovillage.org, CORS strict)
    path("api/session/", api_session, name="api_session"),
    # API Alma — agent d'accueil public (neovillage.org)
    path("api/alma/accueil/statut/", api_alma_statut, name="api_alma_statut"),
    path("api/alma/accueil/", api_alma_accueil, name="api_alma_accueil"),
    path("api/alma/lead/", api_alma_lead, name="api_alma_lead"),
    # Portrait par entrevue différée (page privée ?k=... + relais souverain → atelier.neovillage.org)
    path("portrait/", portrait_page, name="portrait_page"),
    path("api/portrait/entretien", api_portrait_entretien, name="api_portrait_entretien"),
    path("api/portrait/entretien/", api_portrait_entretien),
    path("api/portrait/media", api_portrait_media, name="api_portrait_media"),
    path("api/portrait/media/", api_portrait_media),
    path("api/portrait/reponse", api_portrait_reponse, name="api_portrait_reponse"),
    path("api/portrait/reponse/", api_portrait_reponse),
    path("api/portrait/photo", api_portrait_photo, name="api_portrait_photo"),
    path("api/portrait/photo/", api_portrait_photo),
    path("api/portrait/lieu", api_portrait_lieu, name="api_portrait_lieu"),
    path("api/portrait/lieu/", api_portrait_lieu),
    path("api/portrait/terminer", api_portrait_terminer, name="api_portrait_terminer"),
    path("api/portrait/terminer/", api_portrait_terminer),
    path("api/portrait/admin", api_portrait_admin, name="api_portrait_admin"),
    path("api/portrait/admin/", api_portrait_admin),
    path("api/portrait/admin/media", api_portrait_admin_media, name="api_portrait_admin_media"),
    path("api/portrait/admin/media/", api_portrait_admin_media),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
