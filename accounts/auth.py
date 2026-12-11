"""
Connexion d'Almanak : nom d'utilisateur OU courriel, limite d'essais,
« garder ma session ouverte » et récupération du mot de passe.

Django reste le seul portail (Nextcloud est invisible) : réinitialiser le mot
de passe Django suffit, le compte Nextcloud garde son mot de passe aléatoire.
"""
import logging

from django import forms
from django.contrib.auth import views as auth_views
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth import logout as auth_logout
from django.core.cache import cache
from django.shortcuts import redirect, render
from django.urls import reverse
from django.conf import settings
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes
from django.utils.http import url_has_allowed_host_and_scheme, urlsafe_base64_encode
from django.views import View
from django.views.csrf import csrf_failure
from django.views.decorators.cache import never_cache

log = logging.getLogger(__name__)

ESSAIS_MAX = 5            # échecs permis…
FENETRE_BLOCAGE = 15 * 60  # …par tranche de 15 minutes


# ── Normalisation ─────────────────────────────────────────────────────────────

def normaliser_temp_pass(valeur):
    """Mot de passe temporaire : insensible à la casse, aux espaces et aux tirets
    (il est souvent recopié à la main depuis le livret du Bidoo)."""
    return "".join((valeur or "").split()).replace("-", "").upper()


def temp_pass_valide(attendu, saisi):
    return bool(attendu) and normaliser_temp_pass(attendu) == normaliser_temp_pass(saisi)


def trouver_comptes(identifiant):
    """Comptes actifs qui correspondent à un nom d'utilisateur ou à un courriel."""
    ident = (identifiant or "").strip()
    if not ident:
        return []
    comptes = list(User.objects.filter(username__iexact=ident, is_active=True))
    if not comptes and "@" in ident:
        comptes = list(User.objects.filter(email__iexact=ident, is_active=True))
    # Correspondance exacte d'abord
    comptes.sort(key=lambda u: u.username != ident)
    return comptes


# ── Backend ───────────────────────────────────────────────────────────────────

class NomOuCourrielBackend(ModelBackend):
    """« Joey », « joey » ou « joey@exemple.ca » ouvrent le même compte."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None or password is None:
            return None
        for user in trouver_comptes(username):
            if user.check_password(password) and self.user_can_authenticate(user):
                return user
        User().set_password(password)  # temps de réponse constant
        return None


# ── Limite d'essais ───────────────────────────────────────────────────────────

def _ip(request):
    fwd = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR", "")


def _cle_essais(request, identifiant):
    return f"connexion:echecs:{_ip(request)}:{(identifiant or '').strip().lower()}"


def est_bloque(request, identifiant):
    return cache.get(_cle_essais(request, identifiant), 0) >= ESSAIS_MAX


def noter_echec(request, identifiant):
    cle = _cle_essais(request, identifiant)
    cache.set(cle, cache.get(cle, 0) + 1, FENETRE_BLOCAGE)


def effacer_echecs(request, identifiant):
    cache.delete(_cle_essais(request, identifiant))


# ── Formulaires ───────────────────────────────────────────────────────────────

class ConnexionForm(AuthenticationForm):
    username = forms.CharField(max_length=254)
    garder_session = forms.BooleanField(required=False, initial=True)

    error_messages = {
        "invalid_login": (
            "Nom d'utilisateur, courriel ou mot de passe incorrect. "
            "Attention aux majuscules dans le mot de passe."
        ),
        "inactive": "Ce compte est désactivé. Écris à l'équipe du Néovillage.",
        "bloque": (
            "Trop d'essais. Attends 15 minutes, ou utilise « Mot de passe oublié ? »."
        ),
    }

    def clean(self):
        identifiant = self.cleaned_data.get("username", "")
        if identifiant and est_bloque(self.request, identifiant):
            raise forms.ValidationError(self.error_messages["bloque"], code="bloque")
        try:
            return super().clean()
        except forms.ValidationError:
            if identifiant:
                noter_echec(self.request, identifiant)
            raise


class MotDePasseOublieForm(PasswordResetForm):
    """Accepte un nom d'utilisateur ou un courriel (Django n'accepte que le courriel)."""

    email = forms.CharField(max_length=254, label="Nom d'utilisateur ou courriel")

    def get_users(self, identifiant):
        for user in trouver_comptes(identifiant):
            if user.email and user.has_usable_password():
                yield user

    def send_mail(self, *args, **kwargs):
        # Un serveur courriel en panne ne doit pas planter la page :
        # on journalise, l'équipe peut générer un lien depuis /admin-bidoo/.
        try:
            super().send_mail(*args, **kwargs)
        except Exception:
            log.exception("Envoi du courriel de réinitialisation impossible")


# ── Vues ──────────────────────────────────────────────────────────────────────

class ConnexionView(auth_views.LoginView):
    template_name = "connexion.html"
    authentication_form = ConnexionForm
    redirect_authenticated_user = True
    success_url_allowed_hosts = {"neovillage.org", "www.neovillage.org"}

    def get_default_redirect_url(self):
        if getattr(settings, "MICRO_OUVERT_UI_SIMPLIFIEE", False):
            from profiles.super_admin import est_superadmin_autorise
            if est_superadmin_autorise(self.request.user):
                return "/super-admin/"
        return super().get_default_redirect_url()

    def form_valid(self, form):
        effacer_echecs(self.request, form.cleaned_data.get("username"))
        reponse = super().form_valid(form)
        if not form.cleaned_data.get("garder_session"):
            self.request.session.set_expiry(0)  # expire à la fermeture du navigateur
        return reponse


@method_decorator(never_cache, name="dispatch")
class DeconnexionView(View):
    """POST : déconnecte. GET : page d'au revoir, ou bouton de confirmation si
    la session est encore ouverte (un simple lien ne déconnecte personne)."""

    def get(self, request):
        return render(request, "auth/deconnexion.html")

    def post(self, request):
        cible = (request.POST.get("next") or "").strip()
        auth_logout(request)
        if cible and url_has_allowed_host_and_scheme(
            url=cible,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(cible)
        return redirect("deconnexion")


def echec_csrf(request, reason=""):
    """Jeton périmé (page restée ouverte pendant une connexion ou une
    déconnexion ailleurs) : à la déconnexion, on retourne à la page d'au revoir
    plutôt qu'à l'erreur 403. Ailleurs, rien ne change."""
    if request.path == reverse("deconnexion"):
        return redirect("deconnexion")
    return csrf_failure(request, reason=reason)


class MotDePasseOublieView(auth_views.PasswordResetView):
    form_class = MotDePasseOublieForm
    template_name = "auth/mdp_oublie.html"
    email_template_name = "auth/courriel_reinitialisation.txt"
    subject_template_name = "auth/courriel_reinitialisation_sujet.txt"
    success_url = "/connexion/mot-de-passe-oublie/envoye/"


class MotDePasseEnvoyeView(auth_views.PasswordResetDoneView):
    template_name = "auth/mdp_envoye.html"


class NouveauMotDePasseView(auth_views.PasswordResetConfirmView):
    template_name = "auth/mdp_nouveau.html"
    success_url = "/connexion/mot-de-passe-change/"


class MotDePasseChangeView(auth_views.PasswordResetCompleteView):
    template_name = "auth/mdp_termine.html"


def lien_reinitialisation(request, user):
    """Lien à usage unique (valide PASSWORD_RESET_TIMEOUT) que l'équipe peut
    remettre à la main à un pionnier sans courriel."""
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    chemin = reverse("mdp_nouveau", kwargs={"uidb64": uid, "token": token})
    return request.build_absolute_uri(chemin)
