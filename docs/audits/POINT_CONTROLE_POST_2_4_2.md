# Point de contrôle architectural — Post-Phase 2.4.2 (Micro Ouvert)

**Date :** 2026-12-03  
**Branche auditée :** `micro-ouvert-instagramable` (`HEAD` sur `05dac8d` + modifications locales non commitées des Phases 2.4 et 2.4.2)  
**Périmètre :** Audit en lecture seule des parcours existants, des contrats techniques et des régressions éventuelles avant la Vague 3 (**aucun changement de code, aucun commit, push, merge, rebase ni déploiement**)  
**Base de tests de référence (post-Phase 2.4.2) :** `284` tests uniques passés (`0` échec, `0` erreur, `0` ignoré), `manage.py check --settings=config.settings_local` à `0` erreur.

---

## 1. Synthèse exécutive et verdict

- **Verdict final : `NO-GO`** *(pour le lancement immédiat de la Vague 3 en l'état, en raison d'**une régression fonctionnelle reproductible** introduite en Phase 2.4 sur les bannières préexistantes — correction triviale en 1 ligne avant passage en `GO`)*.
- **7 parcours sur 8** fonctionnent sans aucune régression détectée ; **1 parcours** (*Affichage du profil / accès aux médias*) présente une régression reproductible (**`REG-01`**) affectant uniquement les bannières préexistantes dont le nom de fichier contient un espace ou un accent.
- **Tous les contrats JSON, contrôles d'authentification, protections CSRF, validations d'uploads et syntaxes JavaScript** (validées via `node --check` sur 6 templates rendus) sont conformes.
- Aucun nouveau blocage de sécurité n'a été introduit par les Phases 2.4 et 2.4.2.

---

## 2. Résultats par parcours fonctionnel

| # | Parcours | Statut | Fichiers & fonctions examinés | Tests existants couvrant le parcours | Constat détaillé |
|---|---|---|---|---|---|
| **1** | **Consultation du fil Micro Ouvert** (`/questions/`, `?q=`, `?user=`, affiches, têtes, visionneuse) | **OK** | `profiles/views.py` (`questions`), `profiles/affiches.py`, `templates/questions.html` | `profiles.tests_micro_ouvert` (`CirculationTest`, `PageTest`, `VisagesTest`), `profiles.tests_confidentialite` (`ConsentementTest`), `profiles.tests_securite_xss` (`test_questions_html_sans_innerhtml_ni_safe`) | Aucun impact des Phases 2.4 / 2.4.2 : `templates/questions.html` n'a pas été modifié, la syntaxe JS de la visionneuse passe `node --check`, les réponses privées restent masquées aux tiers et aux visiteurs anonymes. |
| **2** | **Affichage des questions du jour** (widget `/profil/` + `/api/question-du-jour/` + `/api/question-du-jour/repondre/`) | **OK** | `config/urls.py` (`api_question_du_jour`, `api_question_repondre`), `profiles/middleware.py`, `templates/profil.html` (`chargerQdj`), `templates/base.html` | `profiles.tests_securite_xss` (`QuestionDuJourAuthEtCsrfTest`, `TemplatesXssEtDef01Test`) | Anonyme redirigé `302` vers `/connexion/` (`CONS-06`) ; membre connecté (pionnier ou collaborateur via `CHEMINS_PERMIS`) reçoit `200` JSON ; le cookie `csrftoken` est émis sur `GET /profil/` via `{% csrf_token %}` de `base.html:278`, permettant le `POST` protégé par CSRF ; le rendu DOM (`createElement`/`textContent`) reproduit exactement les classes `.qdj-reponses`, `.qdj-rep`, `.qdj-rep-meta`. |
| **3** | **Publication d'une réponse** (`GET`/`POST /questions/repondre/`) | **OK** | `profiles/views.py` (`repondre_qdj`), `profiles/medias.py`, `templates/repondre_qdj.html` | `profiles.tests_micro_ouvert` (`RepondreTest`), `profiles.tests_medias` (`PremiereReponseTest`, `ModifierTest`, `LimitesTest`, `VignetteTest`), `profiles.tests_securite_uploads` (`test_prod02_repondre_qdj_et_audio_refusent_html_et_svg`) | Non modifié en 2.4 / 2.4.2 ; publication texte + vidéo + vocal + vignette vérifiée bout en bout avec CSRF actif (`302 -> /questions/`, fichiers créés avec noms UUID). |
| **4** | **Téléversement vidéo, audio et image** (Micro Ouvert, 4 APIs images profil/carrousel, `/offre/`, `/onboarding/`) | **OK** | `profiles/images.py` (`preparer_image`, `remplacer_image_champ`), `profiles/views.py` (`api_photo_upload`, `api_photo_action_upload`, `api_banniere_upload`, `api_carrousel_photo_upload`, `api_carrousel_photo_supprimer`, `onboarding`, `api_audio_upload`), `profiles/collaborateurs.py` (`offre`), `templates/onboarding.html`, `templates/reglages.html` | `profiles.tests` (`PhotoUploadTest`, `OnboardingTest`), `profiles.tests_collaborateur` (`OffreTest`), `profiles.tests_medias`, `profiles.tests_confidentialite` (`VocalTest`), `profiles.tests_securite_uploads` (`PreparerImageUnitTest`, `EndpointsImagesSecuriteTest`) | JPEG, PNG (RGB/RGBA) et WebP acceptés sur les 5 endpoints images (y compris par les collaborateurs) ; suppression EXIF/GPS (`0x8825`) et réorientation OK ; faux MIME, HTML, SVG, GIF, tronqués et > 25 Mpx rejetés sans écriture disque ; ancienne image préservée en cas d'échec de validation, de `save()` ou de stockage, sans orphelin ; `onboarding()` ignore bien `request.FILES` (pas de contournement). |
| **5** | **Affichage du profil et de l'identité du contributeur** (`/p/<username>/`, `/profil/`, `/messages/<username>/`) | **RÉGRESSION (`REG-01`)** | `profiles/views.py` (`profil`, `profil_public`, `conversation`), `templates/profil.html`, `templates/profil_public.html` | `profiles.tests` (`ProfilPublicTest`), `profiles.tests_collaborateur` (`PortraitCollaborateurTest`), `profiles.tests_confidentialite`, `profiles.tests_securite_xss` (`ProfilPublicEtAdminBidooXssTest`) | Identité, avatar, bio, liens filtrés, HUD, `MOI` via `json_script`, Brief/Debrief, Tout-doux et deck Micro Ouvert fonctionnent correctement. **Anomalie `REG-01` :** sur `templates/profil_public.html:609`, `{{ profil.photo_banniere.url|urlencode:"/:" }}` double-encode `%` en `%25` pour toute bannière préexistante comportant un espace ou un accent dans le nom de fichier (voir Section 4). |
| **6** | **Réactions et interactions** (deck `/profil/`, visionneuse `/questions/`, `/api/micro-ouvert/cartes/`, `/api/micro-ouvert/reagir/`, vouch, revue tri) | **OK** | `profiles/views.py` (`api_micro_cartes`, `api_micro_reagir`, `api_vouch`, `api_unvouch`), `templates/profil.html` (`_creerCarteEl`, `_activerSwipe`, `_reagir`), `templates/questions.html`, `templates/profil_public.html`, `templates/revue_tri.html`, `territories/views.py` | `profiles.tests_micro_ouvert` (`ResonanceTest`, `PaquetDuProfilTest`, `PageTest`), `profiles.tests_confidentialite` (`ConsentementTest`), `territories.tests` (`TriCartesTest`, `PageRevueTest`, `ImportTest`), `profiles.tests_securite_xss` (`RevueUrlsXss05Test`) | Structure DOM et classes CSS du deck (`micro-carte`, `micro-carte-overlay-resonance`, `micro-carte-overlay-passe`, `dataset.id`) rigoureusement identiques à l'original pour `_activerSwipe()` ; `POST /api/micro-ouvert/reagir/` validé avec CSRF (`200`) et rejeté sans CSRF (`403`) ; `revue_tri.html` reconstruit les cartes en DOM sûr avec syntaxe JS valide. |
| **7** | **Gestion des consentements** (`consent_profil`, `consent_accueil`, `/api/micro-ouvert/consent/<qid>/`, `/api/micro-ouvert/accueil/`) | **OK** *(hors `CONS-02` reporté)* | `profiles/views.py` (`questions`, `profil_public`, `conversation`, `api_micro_cartes`, `api_micro_reagir`, `api_micro_ouvert_consent`, `api_micro_ouvert_accueil`, `api_audio_upload`), `templates/repondre_qdj.html` | `profiles.tests_confidentialite` (`ConsentementTest`, `VocalTest`), `profiles.tests_micro_ouvert` (`VisagesTest`, `RepondreTest`) | Aucune régression : `consent_profil=False` demeure filtré sur `/questions/`, `/p/<u/>`, `/messages/`, `hud(public=True)`, `api_micro_cartes`, `api_micro_reagir` ; `POST /api/micro-ouvert/consent/<qid>/` vérifié `200` avec CSRF. `CONS-02` (`api_micro_ouvert_accueil`) a été volontairement laissé intact en attente d'arbitrage produit. |
| **8** | **Accès aux médias depuis les interfaces concernées** (modale vidéo, lecteur audio, carrousel, vignettes, bannière) | **RÉGRESSION PARTIELLE (`REG-01`)** | `templates/profil_public.html` (`data-ouvrir-media`, `data-toggle-audio`, `_urlMediaSure`, bannière), `templates/profil.html` (`_urlSure`), `templates/questions.html`, `infrastructure/nginx/almanak-media.conf` | `profiles.tests_medias` (`VignetteTest`), `profiles.tests_securite_uploads` (`NginxEnTetesSecuriteTest`), `profiles.tests_securite_xss` (`ProfilPublicEtAdminBidooXssTest`) | Lecture modale vidéo (`data-ouvrir-media`) et audio (`data-toggle-audio`) correctement branchée via `addEventListener` après le DOM, validation `_urlSure` / `_urlMediaSure` testée sur Node.js (URLs `/media/...` avec `%20` acceptées, `javascript:` / `data:` / `//` rejetées), ajout/suppression photo carrousel vérifiés. Seule la bannière préexistante avec espaces/accents casse à cause de `REG-01`. |

---

## 3. Contrôle des contrats techniques

| Contrat | Résultat | Vérification effectuée |
|---|---|---|
| **Contrats JSON des API** | **Conforme** | Clés conservées à l'identique sur `api_photo_upload` (`ok`, `url`), `api_photo_action_upload` (`ok`, `url`), `api_banniere_upload` (`ok`, `url`), `api_carrousel_photo_upload` (`ok`, `url`, `label`, `index`), `api_micro_cartes` (`ok`, `cartes`, `total_restant`), `api_micro_reagir` (`ok`, `nb_resonances`), `api_micro_ouvert_consent` (`ok`, `consent_profil`, `consent_accueil`), `api_audio_upload` (`ok`, `url`, `question_id`), `api_question_du_jour`, `api_question_repondre` (`ok`), `api_importer` (`ok`, `creees`, `ignorees`, `rejetees`). |
| **Permissions et authentification** | **Conforme** | `@login_required` actif sur `api_question_du_jour` (`302` anonyme), `api_question_repondre`, les 5 endpoints images, `repondre_qdj`, `api_audio_upload`, `api_micro_cartes`, `api_micro_reagir`, `api_micro_ouvert_consent` ; `CollaborateurMiddleware` autorise bien les collaborateurs sur `/api/profil/photo/` (vérifié `200`), `/api/question-du-jour/`, `/api/micro-ouvert/`, `/offre/` tout en maintenant le cloisonnement. |
| **Protection CSRF** | **Conforme** | `@csrf_exempt` retiré de `api_question_repondre` (`403` sans jeton, `200` avec `X-CSRFToken`) ; vérifié actif (`403` sans jeton) sur `api_photo_upload`, `api_banniere_upload`, `api_carrousel_photo_upload`, `api_micro_reagir` ; seuls 3 endpoints machine-à-machine protégés par `X-Admin-Token` conservent `@csrf_exempt` (`api_approuver`, `api_rejeter`, `api_importer`). |
| **Réponses HTTP et gestion des erreurs** | **Conforme** | Erreurs de validation images : `400` JSON sur les 4 APIs, `302` + `flash.error` sur `/offre/` ; erreurs stockage/DB : `500` JSON générique sans fuite `str(e)` (`logger.exception` côté serveur), `302` + `flash.error` sur `/offre/` avec nettoyage garanti du nouveau fichier et conservation de l'ancien. |
| **Formats et limites des fichiers** | **Conforme** | Images (`profiles/images.py`) : JPEG, PNG, WebP réels (Pillow), `5 Mo` (photo, photo-action, offre) / `8 Mo` (bannière, carrousel), plafond `25 Mpx` (`5000×5000` OK, `5001×5000` refusé), noms UUID + extension forcée. Vidéo/audio (`profiles/medias.py`) : inchangé (`100 Mo` / `20 Mo` / `2 Mo`, extensions blanches, `nom_discret`, `vignette_propre`). |
| **Compatibilité templates et JavaScript** | **Conforme** *(hors `REG-01`)* | Syntaxe JS vérifiée sans erreur via `node --check` sur les blocs `<script>` rendus de `profil.html`, `profil_public.html`, `questions.html`, `repondre_qdj.html`, `revue_tri.html` et `admin_bidoo.html` ; comportement de `_urlSure` vérifié par exécution Node.js sur 9 cas limites. |
| **Cohérence des références médias** | **Anomalie (`REG-01`)** | `remplacer_image_champ` utilise `champ.generate_filename(...)` (`photos/`, `photos/action/`, `bannieres/`, `offres/`) : chemins cohérents avec `models.py` et `api_carrousel_photo_supprimer`. En revanche, `REG-01` casse le lien entre `profil.photo_banniere.url` et le fichier sur disque lorsque le nom préexistant contient des espaces ou des accents. |

---

## 4. Anomalie reproductible identifiée

### `[REG-01]` Double-encodage de `profil.photo_banniere.url` sur la page Portrait public (`/p/<username>/`)

- **Catégorie :** C — Régression fonctionnelle introduite en Phase 2.4 (au titre du durcissement `DEF-01`).
- **Sévérité :** **Moyenne** (impact fonctionnel direct sur des données de production existantes, aucun impact sécurité).
- **Emplacement exact :** `templates/profil_public.html`, ligne 609 :
  ```html
  {% if profil.photo_banniere %}style="background-image: url('{{ profil.photo_banniere.url|urlencode:"/:" }}')"{% endif %}
  ```
- **Mécanisme confirmé :**
  Django `FileSystemStorage.url()` passe déjà le nom du fichier dans `filepath_to_uri()`, qui encode les espaces en `%20` et les caractères UTF-8 accentués (ex. `é` → `%C3%A9`). L'application supplémentaire de `|urlencode:"/:"` ré-encode chaque `%` en `%25`, produisant une URL qui ne correspond plus au fichier sur disque.
- **Étapes de reproduction exactes (vérifiées empiriquement) :**
  1. Disposer d'un `UserProfile` avec une bannière préexistante `photo_banniere = "bannieres/ma banniere ete_é.jpg"` et le fichier correspondant présent dans `MEDIA_ROOT/bannieres/ma banniere ete_é.jpg`.
  2. Appeler `GET /p/<username>/`.
  3. Observer l'attribut `style` rendu sur `<div class="portrait-banniere" id="banniere-el">` :
     - URL réelle du stockage (`profil.photo_banniere.url`) : `/media/bannieres/ma%20banniere%20ete_%C3%A9.jpg` (`unquote` → `bannieres/ma banniere ete_é.jpg`, existe sur disque).
     - URL rendue dans le HTML : `/media/bannieres/ma%2520banniere%2520ete_%25C3%25A9.jpg` (`unquote` → `bannieres/ma%20banniere%20ete_%C3%A9.jpg`, **introuvable sur disque → HTTP 404**).
- **Impact :**
  - Toute bannière téléversée **avant** la Phase 2.4 dont le nom d'origine contient un espace ou un accent (cas courant en français) ne s'affiche plus sur `/p/<username>/` (HTTP 404).
  - Les nouvelles bannières téléversées via `api_banniere_upload` reçoivent un nom hexadécimal UUID (`<32 hex>.jpg/.png/.webp`) et ne sont pas affectées.
- **Correctif cible vérifié (non appliqué — lecture seule) :**
  Remplacer `|urlencode:"/:"` par `|urlencode:"/:%"` (vérifié sur 5 cas : préserve `/`, `:` et `%20`/`%C3%A9` déjà encodés sans aucun `%25`, tout en continuant d'encoder `'`, `"`, `(`, `)` en `%27`, `%22`, `%28`, `%29`), accompagné d'un test de non-régression dans `profiles/tests_securite_xss.py`.

---

## 5. Blocages réels avant la Vague 3 (classification A / B / C / D)

### A. Blocages fonctionnels
- **`REG-01`** (`templates/profil_public.html:609`) : double-encodage `%25` cassant l'affichage des bannières préexistantes avec espaces ou accents. **À corriger avant d'engager la Vague 3** pour ne transporter aucune régression connue.

### B. Blocages de sécurité
- **Aucun nouveau blocage de sécurité dans le code** issu des Phases 2.4 / 2.4.2.
- **Prérequis décisionnels indispensables pour concevoir la Vague 3** (décisions humaines en attente, non bloquantes pour le code actuel mais requises avant d'écrire la Vague 3) :
  1. Arbitrage **`CONS-02`** : subordination de `consent_accueil` à `consent_profil` (ou maintien de deux cases indépendantes) et politique de cache de `/api/micro-ouvert/accueil/`.
  2. Arbitrage **`CONS-04`** : passage en opt-in strict (`default=False`, case non pré-cochée) ou maintien opt-out.
  3. Arbitrage **`CONS-01 / MED-01`** : accès aux médias consentis (`consent_profil=True`) pour les visiteurs anonymes vs membres connectés uniquement.
  4. Confirmation infrastructure OVH : faisabilité `location internal;` (`X-Accel-Redirect`) avec permissions `almanak:www-data`, présence de `ffmpeg`/`ffprobe`, et inventaire de `/opt/almanak/data/media/qdj/`.

### C. Régressions introduites par les Phases 2.4 et 2.4.2
- **`REG-01` uniquement** (`templates/profil_public.html:609`). Aucune autre régression fonctionnelle, contractuelle ou syntaxique détectée sur les 8 parcours.

### D. Risques connus déjà reportés à la Vague 3 (rappel synthétique, sans réouverture d'audit)
- **`CONS-01 / MED-01 / MED-03`** : médias Micro Ouvert encore dans `/media/qdj/` public avec `Cache-Control: public, immutable` 30 jours (sortie hors `/media/` + vue autorisée + `X-Accel-Redirect` + coupure `/media/qdj/` prévues en Vague 3/4).
- **`CONS-03`** : anciens fichiers vidéo/audio/vignette non supprimés du disque lors d'un remplacement dans `repondre_qdj` + absence d'action de suppression utilisateur.
- **`CONS-05`** : marquage/filtrage du consentement dans la voûte Nextcloud (`_ecrire_qdj_dans_voute`, `_ecrire_alma_contexte`, `api_micro_ouvert_consent`).
- **`MED-04 / MED-05`** : validation binaire/`ffprobe` et retrait EXIF/GPS vidéo/audio, streaming de l'envoi vers Nextcloud (`rep.video.read()`), alignement `--timeout` Gunicorn et validation réelle sur OVH de `infrastructure/nginx/almanak-media.conf` (y compris reconduction des en-têtes `server {}`).

---

## 6. Verdict final

### **Verdict : `NO-GO`** *(temporaire — levable immédiatement après correction de `REG-01`)*

**Justification :** le critère de réussite exige de lancer la Vague 3 *sans transporter de régression connue*. L'audit a reproduit une régression réelle (`REG-01` sur `templates/profil_public.html:609`) qui casserait les bannières préexistantes contenant des espaces ou des accents.

**Conditions exactes de passage au `GO` :**
1. Corriger `REG-01` (`templates/profil_public.html:609` : `|urlencode:"/:%"`) et ajouter le test de non-régression correspondant (bannière avec espace + accent + apostrophe), puis vérifier le passage au vert de la suite.
2. Arrêter les arbitrages métier d'entrée de la Vague 3 (`CONS-02`, `CONS-04`, règle d'accès anonyme/connecté aux médias consentis, prérequis OVH `X-Accel-Redirect` / `ffmpeg`).
