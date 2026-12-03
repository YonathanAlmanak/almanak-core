# Audit de sécurité, consentement et protection des médias — Micro Ouvert (Phase 2.1)

**Projet :** Almanak Core / Micro Ouvert  
**Branche auditée :** `micro-ouvert-instagramable`  
**Environnement :** Développement local Windows (`config.settings_local`, Django 6.1.3, SQLite)  
**Date :** 2026-12-02  
**Périmètre :** Audit statique de code (aucun code applicatif, aucun test et aucun réglage de production modifiés)

---

## 1. Résumé exécutif

Les pages récentes au cœur de Micro Ouvert (`templates/questions.html`, `templates/repondre_qdj.html`) ainsi que le filtrage ORM de `consent_profil=True` sur la majorité des vues publiques ont déjà fait l'objet d'un travail sérieux (auto-échappement Django respecté, `vignette_propre()` via Pillow, suite de tests dédiée dans `tests_micro_ouvert.py`, `tests_medias.py` et `tests_confidentialite.py`).

Cependant, l'audit approfondi confirme **plusieurs vulnérabilités critiques et élevées** réparties sur les trois axes prioritaires :

| Axe | Constat principal (confirmé dans le code) | Criticité max |
|---|---|---|
| **1. Sécurité XSS** | **2 failles XSS stockées critiques** : (a) injection directe dans `innerHTML` sur le widget « Question du jour » de `profil.html` (de plus `@csrf_exempt`), et (b) téléversement de fichiers `.html` / `.svg` sous `/media/` (même origine) via 5 endpoints d'images qui ne valident que l'en-tête HTTP `Content-Type` client sans vérifier l'extension ni Pillow. S'ajoutent une XSS stockée sur Brief/Debrief dans `profil.html` et une injection `onclick` dans `admin_bidoo.html`. | **Critique** |
| **2. Consentement & visibilité** | Les médias privés ou dont le consentement a été retiré restent accessibles publiquement par URL directe ; une contribution dont `consent_profil=False` peut rester diffusée publiquement sur `/api/micro-ouvert/accueil/` si `consent_accueil=True` ; les fichiers remplacés ne sont jamais effacés du disque ; les réponses privées sont copiées dans la voûte sans marqueur de confidentialité ; l'ancien flux `/api/question-du-jour/` est public sans authentification ni consentement. | **Critique** |
| **3. Protection des médias** | Tous les médias Micro Ouvert (`/media/qdj/...`) sont servis en statique public par Nginx sans authentification, sans contrôle de consentement, avec `Cache-Control: public, immutable` sur **30 jours** et sans `X-Content-Type-Options: nosniff`. Les vidéos et audios ne sont validés que par extension (aucune vérification binaire/MIME réelle ni suppression des métadonnées EXIF/GPS). | **Critique** |

**Distinction méthodologique :** Dans tout ce rapport, les **vulnérabilités confirmées** (prouvées par lecture directe du code et vérifiées sur les mécanismes Django/Nginx) sont explicitement séparées des **points de défense en profondeur, hypothèses et améliorations souhaitables**.

---

## 2. Vulnérabilités XSS confirmées

### 2.1 Vulnérabilités confirmées

#### [XSS-01] Critique — XSS stockée dans le widget « Question du jour » du tableau de bord (`templates/profil.html`)
- **Emplacements :**
  - `templates/profil.html` (ligne 1063)
  - `config/urls.py` (lignes 386–416 : `api_question_du_jour`, `api_question_repondre`)
  - `profiles/middleware.py` (ligne 28 : `/api/question-du-jour/` autorisé aux collaborateurs)
  - `profiles/models.py` (ligne 50 : widget `qdj` affiché par défaut pour les pionniers/admins)
- **Mécanisme confirmé :**
  Dans `templates/profil.html:1062-1064`, les réponses JSON retournées par `/api/question-du-jour/` sont injectées sans aucun échappement dans `innerHTML` :
  ```js
  reponses.slice(-4).reverse().forEach(rep => {
    rDiv.innerHTML += `<div class="qdj-rep"><div class="qdj-rep-meta">${rep.auteur_display || rep.auteur}</div>${rep.texte}</div>`;
  });
  ```
  Côté serveur (`config/urls.py:394-416`), `api_question_repondre` accepte tout texte jusqu'à 600 caractères sans filtrage ni échappement, et porte en outre le décorateur `@csrf_exempt` (ligne 395).
- **Scénario d'exploitation (conceptuel) :**
  Tout membre authentifié (pionnier ou collaborateur) peut soumettre une réponse contenant du HTML/JavaScript. Dès qu'un autre membre — y compris un administrateur ou superadmin — ouvre `/profil/`, son navigateur exécute le script dans l'origine `almanak.neovillage.org` avec accès au cookie `csrftoken` et possibilité d'exécuter des requêtes authentifiées au nom de la victime.

#### [XSS-02] Critique — Stored Same-Origin XSS via téléversement de fichiers `.html` / `.svg` dans `/media/`
- **Emplacements :**
  - `profiles/views.py` : `api_photo_upload` (lignes 496–519), `api_photo_action_upload` (lignes 524–537), `api_banniere_upload` (lignes 542–565), `api_carrousel_photo_upload` (lignes 570–590)
  - `profiles/collaborateurs.py` : `offre` (lignes 209–213)
  - `profiles/models.py` : `UserProfile.photo`, `photo_banniere`, `photo_action`, `OffreCulturelle.image` (lignes 33, 34, 60, 391 — `ImageField` sans `width_field`/`height_field`)
  - `infrastructure/nginx/almanak-media.conf` (lignes 8–12)
- **Mécanisme confirmé :**
  1. Les cinq vues valident **uniquement** `fichier.content_type in {"image/jpeg", "image/png", "image/webp"}` (en-tête HTTP envoyé par le client et trivialement falsifiable).
  2. Aucune de ces vues ne vérifie l'extension du fichier ni n'ouvre le fichier avec Pillow. Vérification faite dans l'implémentation de `django.db.models.fields.files.ImageField`, `model.save()` n'invoque Pillow que si `width_field` ou `height_field` est défini — ce qui n'est le cas sur aucun de ces modèles (la validation Pillow n'a lieu que via un `forms.ImageField`, non utilisé ici).
  3. Dans `api_carrousel_photo_upload` (lignes 580–582), l'extension d'origine est reprise telle quelle (`ext = fichier.name.rsplit(".", 1)[-1].lower()`) pour enregistrer `/media/carrousel/<username>/<uuid>.<ext>`. Les quatre autres vues conservent aussi l'extension fournie par l'utilisateur dans `/media/photos/`, `/media/bannieres/`, `/media/offres/`.
  4. Nginx sert `/media/` directement sur la **même origine** (`almanak.neovillage.org`) en déduisant le `Content-Type` de l'extension (`.html` → `text/html`, `.svg` → `image/svg+xml`), sans `X-Content-Type-Options: nosniff` ni `Content-Security-Policy: sandbox`.
- **Scénario d'exploitation (conceptuel) :**
  Un membre authentifié (y compris un collaborateur) téléverse un document HTML ou SVG en déclarant l'en-tête `Content-Type: image/jpeg`. L'API lui renvoie l'URL publique sur le même domaine (`/media/.../fichier.html` ou `.svg`). Toute personne ouvrant ce lien exécute le script dans la session authentifiée d'Almanak.

#### [XSS-03] Élevée — Injection HTML/JS dans les widgets « Brief du matin » et « Debrief du soir » (`templates/profil.html`)
- **Emplacements :**
  - `templates/profil.html` (lignes 1441 et 1451)
  - `profiles/views.py` (`api_voute_brief`, lignes 1479–1495 ; `api_voute_debrief`, lignes 1499+)
- **Mécanisme confirmé :**
  ```js
  el.innerHTML = '<div class="voute-md-corps">' + d.contenu.replace(/\n/g, '<br>') + '</div>';
  ```
  Le contenu Markdown lu depuis la voûte Nextcloud (qui peut agréger des notes externes, des résumés de pages web ingérées ou des fichiers synchronisés) est injecté brut dans `innerHTML` sans échappement.
- **Scénario d'exploitation (conceptuel) :**
  Si du balisage HTML malveillant est présent dans un brief ou un debrief généré/synchronisé (ex. contenu ingéré non nettoyé), il s'exécute dans la session du membre à l'ouverture de `/profil/`.

#### [XSS-04] Moyenne — Injection JavaScript dans un attribut `onclick` (`templates/admin_bidoo.html`)
- **Emplacement :** `templates/admin_bidoo.html` (ligne 161)
- **Mécanisme confirmé :**
  ```html
  <span class="copier-lien" onclick="copier('{{ b.prenom }}','{{ b.code }}','{{ b.temp_pass }}')">Copier invitation</span>
  ```
  L'auto-échappement HTML de Django encode l'apostrophe en `&#x27;`, qui est **décodée par le parseur HTML avant l'interprétation JavaScript de l'attribut `onclick`**. Un prénom contenant une apostrophe casse au minimum la fonction (ex. `L'Ange`) et permet une injection JS dans la page d'administration Bidoo (surface restreinte aux détenteurs du token admin, mais faille confirmée dans le rendu).

#### [XSS-05] Moyenne — Échappement incomplet dans le tri de la revue (`templates/revue_tri.html`, hors Micro Ouvert mais même origine)
- **Emplacement :** `templates/revue_tri.html` (lignes 76 et 88) ; `territories/views.py` (`api_importer`, lignes 161–192)
- **Mécanisme confirmé :**
  `function esc(s) { var d = document.createElement("div"); d.textContent = s || ""; return d.innerHTML; }` n'échappe pas le guillemet double `"`. Or `esc(c.url)` est placé dans un attribut `href="` au sein de `el.innerHTML = ...` (ligne 88), sans validation de schéma (`javascript:` non filtré, et `api_importer` n'appelle pas `full_clean()`). Un flux externe importé contenant `"` ou `javascript:` dans `url` peut injecter des attributs/JS dans la session d'un éditeur (admin/superadmin).

### 2.2 État rassurant et points de défense en profondeur (non directement exploitables en l'état)

- **Pages principales Micro Ouvert propres côté XSS :**
  - `templates/questions.html` : aucun `innerHTML`, aucun `|safe`, tous les textes utilisateur passent par l'auto-échappement Django, les styles `{{ q.affiche }}` et `{{ rep.affiche }}` proviennent d'un dictionnaire statique (`profiles/affiches.py`).
  - `templates/repondre_qdj.html` : aucun `innerHTML`, manipulation DOM par `textContent` uniquement.
  - `templates/profil.html` (deck Micro Ouvert, lignes 1094–1130) : les champs `question`, `reponse`, `citation`, `auteur`, `village`, `casquettes` sont échappés via `_ech()`.
  - `templates/messages.html`, `templates/parvis.html`, `templates/pionniers.html`, `templates/mixer.html` : rendu Django auto-échappé sans `|safe`.
- **Défenses en profondeur à durcir (hypothèses / risques conditionnels, non directement exploitables aujourd'hui via les uploads standards) :**
  - `templates/profil.html` (lignes 1104 et 1107) : `carte.photo_url` est interpolé sans `_ech()` dans `style="background-image:url('${carte.photo_url}')"` et `<img src="${carte.photo_url}">` au sein d'un `innerHTML`. Actuellement mitigé par `FileSystemStorage.get_valid_name()` qui retire `'` et `"`, mais vulnérable si le stockage évolue (ex. URLs signées, chemins issus d'admin/import).
  - `templates/profil_public.html` (lignes 609, 740, 889, 895) : `rep.video.url`, `rep.audio.url`, `rep.thumbnail.url` et `profil.photo_banniere.url` sont injectés dans `onclick="..."` / `style="url('...')"` sans `|escapejs`. Mitigé pour les médias créés via `nom_discret()` (UUID), mais fragile pour tout fichier ajouté via l'admin Django (`ReponseQDJAdmin`) ou antérieur à `nom_discret()` dont le nom contiendrait une apostrophe. (Note : `ouvrirMedia()` à la ligne 1141 ignore aussi le second paramètre `thumbnail.url` passé ligne 895.)
  - `templates/profil.html` (ligne 1004) : `const MOI = "{{ user.username }}";` sans `|escapejs` ou `json_script` (mitigé par la regex d'inscription `^[a-zA-Z0-9_\-]{3,30}$`, mais non garanti pour un compte créé dans l'admin Django).
  - `templates/profil.html` (lignes 1299–1301) : `_esc(s)` n'échappe pas `"` ni `'` (actuellement utilisé en nœud texte `<span>`, mais fragile en cas de réutilisation dans un attribut).

---

## 3. Problèmes de consentement et de visibilité confirmés

### 3.1 Matrice de vérification par chemin d'accès

Cas testé : **un membre publie une contribution (`publie=True`), mais décoche « Visible sur mon profil public » (`consent_profil=False`), ou retire son consentement après publication.**

| Chemin d'accès | Fichier & lignes | Filtre appliqué | Respecte `consent_profil=False` ? | Respecte le retrait après publication ? |
|---|---|---|---|---|
| Page `/questions/` (mur, filtres `?q=`, `?user=`, têtes, visages d'affiches, compteurs) | `profiles/views.py:1092-1158` | `consent_profil=True` (sauf l'auteur connecté sur ses propres réponses dans le mur) | **Oui** | **Oui** (HTML) |
| Profil public `/p/<username>/` (carrousel Vidéos, section Micro ouvert, liste QDJ, carrousel bas, HUD) | `profiles/views.py:414-425, 478` ; `profiles/models.py:106-118` | `publie=True, consent_profil=True` | **Oui** | **Oui** (HTML) |
| Deck Micro Ouvert `/api/micro-ouvert/cartes/` | `profiles/views.py:1284-1290, 1329-1334` | `publie=True, consent_profil=True` | **Oui** | **Oui** |
| Réactions `/api/micro-ouvert/reagir/` | `profiles/views.py:1347` | `publie=True, consent_profil=True` | **Oui** | **Oui** (404) |
| Panneau latéral `/messages/<username>/` | `profiles/views.py:775` | `publie=True, consent_profil=True` | **Oui** | **Oui** |
| **API Accueil Néovillage `/api/micro-ouvert/accueil/`** | `profiles/views.py:1362-1398` | **`publie=True, consent_accueil=True` uniquement** | **NON** si `consent_accueil=True` | **Partiel** (cache public 5 min) |
| **Accès direct aux médias `/media/qdj/...`** | `infrastructure/nginx/almanak-media.conf:8-12` ; `config/urls.py:635-636` | **Aucun contrôle** | **NON** (HTTP 200 public) | **NON** (HTTP 200 + cache `immutable` 30 j) |
| **Anciens médias remplacés via `/questions/repondre/`** | `profiles/views.py:1238-1244` | **Fichiers jamais supprimés** | **NON** (orphelins publics) | **NON** |
| **Voûte Nextcloud (`_ecrire_alma_contexte`, `_ecrire_qdj_dans_voute`)** | `profiles/views.py:70-120, 165` | `publie=True` uniquement (pas de filtre/marqueur `consent_*`) | **NON** (copié sans marqueur privé) | **NON** (non mis à jour sur retrait) |
| **Ancienne API `/api/question-du-jour/`** | `config/urls.py:386-391` | **Public sans authentification, sans consentement** | **N/A (aucun consentement)** | **NON (aucun retrait)** |

### 3.2 Problèmes de consentement confirmés

#### [CONS-01] Critique — Le retrait ou l'absence de consentement ne coupe pas l'accès aux médias vidéo, audio et vignette
- **Emplacements :** `profiles/models.py:236-238`, `profiles/views.py:1236-1244, 1403-1417`, `infrastructure/nginx/almanak-media.conf:8-12`.
- **Constat confirmé :**
  Lorsqu'un membre publie une réponse vidéo/audio avec `consent_profil=False, consent_accueil=False` (« Visible par toi seulement »), ou retire ultérieurement ses consentements :
  1. Le fichier reste stocké dans `/media/qdj/videos/`, `/media/qdj/audios/` ou `/media/qdj/thumbnails/`, un répertoire servi publiquement par Nginx sans authentification.
  2. Toute personne connaissant l'URL (copiée avant le retrait, interceptée via `api_micro_ouvert_accueil`, conservée dans un historique ou journal serveur) continue de lire et télécharger le fichier en HTTP 200.
  3. Avec `Cache-Control: public, immutable` et `expires 30d`, même une révocation côté serveur resterait sans effet sur les navigateurs et proxies ayant déjà mis le fichier en cache pendant 30 jours.

#### [CONS-02] Élevée — Diffusion publique via `/api/micro-ouvert/accueil/` malgré « Visible sur mon profil public » décoché (`consent_profil=False`)
- **Emplacements :** `profiles/views.py:1362-1398`, `profiles/views.py:1403-1417`, `templates/repondre_qdj.html:107-122`.
- **Constat confirmé :**
  `api_micro_ouvert_accueil` filtre uniquement `publie=True, consent_accueil=True`, sans vérifier `consent_profil=True`. Cet endpoint est **public sans authentification**, avec `Access-Control-Allow-Origin: *` et `Cache-Control: public, max-age=300`, et expose le nom d'artiste, le village, la citation, le lien du profil public ainsi que les URLs complètes `video_url`, `audio_url` et `photo_url`.
  - Si un membre avait coché les deux consentements puis décoche « Visible sur mon profil public » (ou appelle `POST /api/micro-ouvert/consent/<qid>/` avec `{"consent_profil": false}`), sa contribution disparaît de son profil et de `/questions/` mais **reste publiquement exposée** via `/api/micro-ouvert/accueil/` tant que `consent_accueil` n'est pas également décoché.
  - Même lorsque `consent_accueil` est retiré, la réponse API reste en cache public jusqu'à **5 minutes** (`max-age=300`).
  - L'UI (`repondre_qdj.html:112`) documente actuellement cette indépendance, mais elle contredit l'exigence énoncée pour cet audit (« si l'option *visible sur mon profil* est décochée, la contribution ne doit pas devenir visible publiquement par un autre chemin d'accès »). Une décision produit explicite est requise (voir Section 10).

#### [CONS-03] Élevée — Fichiers médias orphelins jamais supprimés lors d'un remplacement et absence totale de suppression utilisateur
- **Emplacements :** `profiles/views.py:1238-1244` (`repondre_qdj`).
- **Constat confirmé :**
  1. Contrairement à `api_audio_upload` (lignes 1439–1440 qui appelle `rep.audio.delete(save=False)`), `repondre_qdj` écrase `rep.video`, `rep.thumbnail` et `rep.audio` en base **sans supprimer les anciens fichiers du disque**. Les anciennes vidéos/vignettes/vocaux restent indéfiniment accessibles dans `/media/qdj/...`.
  2. Un membre qui a publié une vidéo ou un vocal ne dispose **d'aucun moyen** de supprimer sa réponse ni de retirer sa vidéo/son vocal pour ne conserver que du texte (la vue `repondre_qdj` ne propose aucune action de suppression, et ne remplace `video`/`audio` que si un nouveau fichier est fourni).

#### [CONS-04] Moyenne — Valeur par défaut opt-out (`default=True`) et pré-cochage du consentement public
- **Emplacements :** `profiles/models.py:241`, `templates/repondre_qdj.html:108-109`.
- **Constat confirmé :**
  - Dans le modèle `ReponseQDJ`, `consent_profil = models.BooleanField(default=True)` rend toute nouvelle entrée publique par défaut si un appelant ORM/admin/script omet de passer `consent_profil=False` (non conforme au principe *privacy by default*).
  - Dans `repondre_qdj.html:109`, lors de la première réponse (`not existante`), la case `consent_profil` est pré-cochée. Dans un contexte québécois (Loi 25) et pour des médias sensibles (image et voix), un opt-in explicite mérite arbitrage (voir Section 10).

#### [CONS-05] Moyenne — Copie des réponses privées dans la voûte Nextcloud sans marqueur de consentement ni synchronisation au retrait
- **Emplacements :** `profiles/views.py:70-120` (`_ecrire_qdj_dans_voute`), `profiles/views.py:153-210` (`_ecrire_alma_contexte`), `profiles/views.py:1401-1417` (`api_micro_ouvert_consent`).
- **Constat confirmé :**
  - `_ecrire_alma_contexte` (ligne 165) exporte toutes les réponses `publie=True` dans `alma-contexte.md` / `Ce qu'Alma sait de moi.md` **sans filtrer `consent_profil`** ni indiquer leur caractère privé.
  - `_ecrire_qdj_dans_voute` copie la vidéo et la note Markdown dans l'espace Nextcloud (hébergé dans le compte de service `almanak-bot`) avec uniquement `publie: true` dans le frontmatter (jamais `consent_profil` ni `consent_accueil`).
  - `api_micro_ouvert_consent` (qui par ailleurs n'est branché sur aucune UI et n'a aucun test) modifie les booléens en base sans répercuter le changement dans la voûte.

#### [CONS-06] Moyenne — Endpoint hérité `/api/question-du-jour/` public sans authentification et sans gestion de consentement
- **Emplacements :** `config/urls.py:386-416`.
- **Constat confirmé :**
  En parallèle de Micro Ouvert (`ReponseQDJ`), l'ancien système basé sur `question_du_jour.json` expose `GET /api/question-du-jour/` **sans `@login_required`** (toute personne non connectée peut lire les réponses et prénoms/noms d'utilisateurs du jour) sans aucun champ de consentement ni mécanisme de retrait, et accepte les soumissions via `POST /api/question-du-jour/repondre/` avec `@csrf_exempt`.

### 3.3 Améliorations / défauts mineurs relevés (hors fuite de données)

- **`templates/profil_public.html:734-756` (carrousel Vidéos) :** la condition `{% with has_videos=reponses_qdj|length %}` affiche le titre « Vidéos » et une piste vide même lorsque le membre n'a que des réponses texte/audio consenties (aucune fuite de données privées car `reponses_qdj` est bien filtré sur `consent_profil=True`, mais défaut d'affichage).
- **`profiles/views.py:1138` et `1162` :** lorsque l'auteur est connecté sur `/questions/`, ses propres réponses privées apparaissent bien marquées `🔒 Visible par toi seulement`, mais elles incrémentent le compteur de ses onglets locaux (`onglets`, ligne 1162) — comportement visible uniquement par l'auteur lui-même, sans fuite vers autrui.

---

## 4. Problèmes de protection des médias confirmés

#### [MED-01] Critique — Stockage des médias Micro Ouvert en dossier public `/media/` sans authentification ni contrôle d'accès
- **Emplacements :** `profiles/models.py:236-238`, `profiles/medias.py:53-56`, `config/settings.py:99-100`, `config/urls.py:635-636`, `infrastructure/nginx/almanak-media.conf:8-12`.
- **Constat confirmé :**
  - Les vidéos (`qdj/videos/`), audios (`qdj/audios/`) et vignettes (`qdj/thumbnails/`) sont stockés dans le `MEDIA_ROOT` public.
  - Seule l'obscurité d'un nom UUID (`nom_discret`) empêche de deviner l'URL ; une fois connue, l'URL est servie sans authentification et contourne intégralement les permissions (`publie`, `consent_profil`, `consent_accueil`).
  - L'application dispose pourtant déjà d'un modèle sain et éprouvé pour les fichiers soumis à autorisation : `FichierDepot` (`profiles/models.py:461-477`) + `fichier_depot` (`profiles/collaborateurs.py:310-320`), stockés hors `/media/` (`DEPOTS_ROOT`) et servis par une vue contrôlant les droits avec `Cache-Control: private, no-store` et `X-Content-Type-Options: nosniff`.

#### [MED-02] Critique — Absence de validation réelle du format et de l'extension sur les 5 endpoints d'upload d'images (voir aussi [XSS-02])
- **Emplacements :** `profiles/views.py:496-590`, `profiles/collaborateurs.py:209-213`.
- **Constat confirmé :**
  - Validation basée exclusivement sur l'en-tête HTTP `fichier.content_type` fourni par le client.
  - Aucune liste blanche d'extensions, aucun ré-encodage Pillow, aucune vérification de dimensions/bombe de décompression (contrairement à `vignette_propre()` dans `profiles/medias.py:59-74`).
  - Permet l'upload de `.html` / `.svg` servis en même origine sous `/media/` (XSS stockée), ainsi que la conservation des métadonnées EXIF (localisation GPS) sur toutes les photos de profil, bannières, photos en action, carrousel et offres.

#### [MED-03] Élevée — Cache HTTP `public, immutable` sur 30 jours et absence d'en-têtes de sécurité dans Nginx
- **Emplacement :** `infrastructure/nginx/almanak-media.conf` (lignes 8–12).
- **Constat confirmé :**
  ```nginx
  location /media/ {
      alias /opt/almanak/data/media/;
      expires 30d;
      add_header Cache-Control "public, immutable";
  }
  ```
  - Rend toute révocation de consentement ou suppression de média inefficace pendant 30 jours dans les caches clients et proxies intermédiaires.
  - Ne définit pas `X-Content-Type-Options: nosniff`, ce qui autorise le *MIME sniffing* sur certains navigateurs/formats.
  - Ne définit pas `Content-Security-Policy` restrictif (ex. `default-src 'none'; sandbox`) sur les fichiers servis depuis `/media/`.

#### [MED-04] Élevée — Validation vidéo/audio uniquement par extension + conservation des métadonnées EXIF/GPS
- **Emplacements :** `profiles/medias.py:24-50`, `profiles/views.py:1208-1211, 1427-1429`.
- **Constat confirmé :**
  - `erreur_video()` et `erreur_audio()` ne contrôlent que l'extension du nom de fichier et la taille (> 0 et ≤ limite).
  - Aucune inspection du contenu réel (octets magiques, type MIME détecté, ou `ffprobe` pour vérifier la présence d'un flux vidéo/audio valide et borné en durée/résolution). Un fichier non média quelconque renommé `.mp4` ou `.m4a` est accepté et stocké publiquement.
  - Les fichiers vidéo/audio téléversés depuis un téléphone (notamment `.mov` / `.mp4`) sont conservés tels quels avec leurs métadonnées embarquées (coordonnées GPS précises, modèle d'appareil, horodatage), exposant potentiellement l'adresse personnelle d'un membre.

#### [MED-05] Moyenne — Incohérences de limites, timeouts, empreinte mémoire et fuite d'erreur technique
- **Emplacements :**
  - `infrastructure/nginx/almanak-media.conf` (lignes 5–6)
  - `infrastructure/systemd/gunicorn.service` (lignes 10–15)
  - `profiles/views.py` (lignes 93–95, 517, 563, 582)
  - `profiles/collaborateurs.py` (ligne 233)
- **Constats confirmés :**
  1. **Dérive possible Nginx / Django :** `almanak-media.conf` fixe `client_max_body_size 125M` (cohérent avec 100 + 20 + 2 = 122 Mo dans `profiles/medias.py`), mais `deploy.sh` n'installe pas ce fichier (commentaire ligne 5) et `collaborateurs.py:233` mentionne encore une limite serveur web de 10 Mo.
  2. **Timeout Gunicorn insuffisant pour les vidéos 100 Mo :** `gunicorn.service` ne spécifie aucun `--timeout` (défaut = 30 s), risquant des coupures (HTTP 502) lors de l'upload de vidéos volumineuses sur connexion lente.
  3. **Pic mémoire (DoS accidentel/volontaire) :** `_ecrire_qdj_dans_voute` (`profiles/views.py:94`) charge toute la vidéo en RAM via `rep.video.read()` (jusqu'à 100 Mo par thread), et `api_carrousel_photo_upload` (`profiles/views.py:582`) fait `ContentFile(fichier.read())` (jusqu'à 8 Mo).
  4. **Fuite de message d'exception :** `api_photo_upload` (ligne 517) et `api_banniere_upload` (ligne 563) renvoient `f"Erreur lors de la sauvegarde : {e}"` au client au lieu d'un message générique + log serveur.
  5. **Limite côté client absente sur les photos :** les uploads photo/bannière/carrousel ne vérifient pas la taille en JS avant envoi (rejet uniquement côté serveur après transfert).

---

## 5. Tableau synthétique des risques

| ID | Axe | Titre | Sévérité | Statut |
|---|---|---|---|---|
| **XSS-01** | XSS | XSS stockée via `innerHTML` dans le widget « Question du jour » (`profil.html`) + `@csrf_exempt` | **Critique** | Confirmée |
| **XSS-02 / MED-02** | XSS & Médias | Stored Same-Origin XSS via upload `.html`/`.svg` sur 5 endpoints images (validation `content_type` client seule) | **Critique** | Confirmée |
| **CONS-01 / MED-01** | Consentement & Médias | Accès public sans authentification aux médias Micro Ouvert (`/media/qdj/...`) même privés ou révoqués | **Critique** | Confirmée |
| **XSS-03** | XSS | Injection HTML/JS via `innerHTML` dans les widgets Brief / Debrief (`profil.html`) | **Élevée** | Confirmée |
| **CONS-02** | Consentement | Exposition publique sur `/api/micro-ouvert/accueil/` (CORS `*`, cache 5 min) quand `consent_profil=False` et `consent_accueil=True` | **Élevée** | Confirmée |
| **CONS-03** | Consentement & Médias | Anciens médias Micro Ouvert jamais supprimés du disque au remplacement + aucune suppression possible par l'utilisateur | **Élevée** | Confirmée |
| **MED-03** | Médias | Cache Nginx `public, immutable` 30 jours empêchant la révocation + absence de `X-Content-Type-Options: nosniff` et CSP | **Élevée** | Confirmée |
| **MED-04** | Médias | Validation vidéo/audio limitée à l'extension (aucune vérification binaire/`ffprobe`) + conservation des métadonnées GPS/EXIF | **Élevée** | Confirmée |
| **XSS-04** | XSS | Injection JS dans `onclick="copier('{{ b.prenom }}'...)"` (`admin_bidoo.html`) | **Moyenne** | Confirmée |
| **XSS-05** | XSS | Échappement incomplet de `"` et absence de filtrage de schéma URL dans `revue_tri.html` | **Moyenne** | Confirmée |
| **CONS-04** | Consentement | `consent_profil` à `default=True` dans le modèle + pré-coché en UI (opt-out) | **Moyenne** | Confirmée |
| **CONS-05** | Consentement | Copie des réponses privées dans la voûte Nextcloud sans marqueur de confidentialité ni mise à jour lors du retrait | **Moyenne** | Confirmée |
| **CONS-06** | Consentement | Ancienne API `/api/question-du-jour/` publique sans authentification ni consentement | **Moyenne** | Confirmée |
| **MED-05** | Médias | Timeout Gunicorn 30 s, `read()` 100 Mo en RAM, dérive conf Nginx, fuites d'exception JSON | **Moyenne** | Confirmée |
| **DEF-01** | XSS (Durcissement) | `carte.photo_url` sans `_ech()` (`profil.html`), URLs dans `onclick` sans `|escapejs` (`profil_public.html`), `MOI` sans `json_script`, `_esc()` sans guillemets | **Faible** | Défense en profondeur |
| **UI-01** | UX / Visibilité | Bloc « Vidéos » vide sur `profil_public.html` quand seules des réponses texte/audio existent + 2e argument ignoré dans `ouvrirMedia()` | **Faible** | Amélioration |

---

## 6. Emplacements précis dans le code

| Fichier | Lignes | Problème(s) associé(s) |
|---|---|---|
| `templates/profil.html` | 1063 | **XSS-01** (`rDiv.innerHTML += ...` non échappé) |
| `templates/profil.html` | 1441, 1451 | **XSS-03** (`d.contenu` non échappé dans `innerHTML`) |
| `templates/profil.html` | 1004, 1104, 1107, 1299–1301 | **DEF-01** (`MOI`, `carte.photo_url`, `_esc`) |
| `templates/profil_public.html` | 609, 734–756, 889, 895, 1141 | **DEF-01**, **UI-01** |
| `templates/repondre_qdj.html` | 108–122 | **CONS-02**, **CONS-04** |
| `templates/admin_bidoo.html` | 161 | **XSS-04** (`onclick` avec `{{ b.prenom }}`) |
| `templates/revue_tri.html` | 76, 88 | **XSS-05** (`esc()` n'échappe pas `"`, schéma URL non validé) |
| `config/urls.py` | 386–416, 635–636 | **XSS-01**, **CONS-06**, **MED-01** |
| `profiles/models.py` | 33–34, 60, 236–242, 391 | **XSS-02 / MED-02**, **CONS-01 / MED-01**, **CONS-04** |
| `profiles/medias.py` | 17–56 | **CONS-01 / MED-01**, **MED-04** |
| `profiles/views.py` | 70–120, 153–210 | **CONS-05**, **MED-05** (`rep.video.read()` 100 Mo en RAM) |
| `profiles/views.py` | 496–590 | **XSS-02 / MED-02**, **MED-05** (fuites exception + `read()`) |
| `profiles/views.py` | 1238–1244 | **CONS-03** (anciens fichiers non supprimés, pas de suppression) |
| `profiles/views.py` | 1362–1398 | **CONS-02** (`api_micro_ouvert_accueil` sans `consent_profil=True`, cache 5 min) |
| `profiles/views.py` | 1401–1417 | **CONS-01**, **CONS-02**, **CONS-05** (`api_micro_ouvert_consent`) |
| `profiles/collaborateurs.py` | 209–213, 233 | **XSS-02 / MED-02**, **MED-05** |
| `infrastructure/nginx/almanak-media.conf` | 5–12 | **CONS-01 / MED-01**, **MED-03**, **MED-05** |
| `infrastructure/systemd/gunicorn.service` | 10–15 | **MED-05** (timeout 30 s par défaut) |

---

## 7. Corrections recommandées

### 7.1 Sécurité XSS
1. **XSS-01 (`templates/profil.html:1063` et `config/urls.py:395`) :**
   - Remplacer `rDiv.innerHTML += ...` par la construction DOM sécurisée (`document.createElement` + `textContent`).
   - Retirer `@csrf_exempt` de `api_question_repondre` (le client envoie déjà `X-CSRFToken: getCsrf()` à la ligne 1053 de `profil.html` !).
   - Ajouter `@login_required` sur `api_question_du_jour` si ce widget est réservé aux membres (ou retirer l'ancien système s'il est remplacé par Micro Ouvert).
2. **XSS-02 / MED-02 (uploads d'images) :**
   - Créer une fonction utilitaire partagée dans `profiles/medias.py` (sur le modèle de `vignette_propre()`) qui : vérifie la taille, ouvre le fichier avec `PIL.Image.open(fichier, formats=('JPEG', 'PNG', 'WEBP'))`, applique un plafond de pixels anti-bombe, applique `ImageOps.exif_transpose()`, supprime toutes les métadonnées EXIF/GPS en ré-encodant proprement (JPEG ou WebP), et force un nom UUID avec extension sûre (`.jpg` / `.webp`).
   - Appliquer cette fonction à `api_photo_upload`, `api_photo_action_upload`, `api_banniere_upload`, `api_carrousel_photo_upload` et `offre`.
   - Ne jamais renvoyer `str(e)` dans les réponses JSON d'erreur (journaliser avec `logger.exception` et renvoyer un message générique).
3. **XSS-03 (`templates/profil.html:1441, 1451`) :**
   - Remplacer `innerHTML` par `textContent` avec CSS `white-space: pre-line` (ou échappement complet avant `<br>`).
4. **XSS-04 (`templates/admin_bidoo.html:161`) & XSS-05 (`templates/revue_tri.html:76,88`) & DEF-01 :**
   - Remplacer les `onclick="fn('{{ ... }}')"` par des attributs `data-*` lus via `addEventListener` (dans `admin_bidoo.html` et `profil_public.html`).
   - Dans `profil.html`, utiliser `createElement`/`textContent`/`.src` (ou `_ech()` systématique + validation d'URL `/media/`), passer `MOI` via `json_script`, et compléter `_esc()` pour `"` et `'`.
   - Dans `revue_tri.html`, construire les cartes par DOM API (`textContent`, `.href` après contrôle `http://` ou `https://`).

### 7.2 Consentement et visibilité
1. **CONS-01 / MED-01 (protection réelle des médias Micro Ouvert) :**
   - Sortir les médias Micro Ouvert (`ReponseQDJ.video`, `audio`, `thumbnail`) du dossier public `/media/` vers un stockage protégé dédié (ex. `MICRO_OUVERT_ROOT` sous `/opt/almanak/data/micro_ouvert/`, sur le modèle de `DEPOTS_ROOT` / `FichierDepot`).
   - Servir chaque média via une vue Django dédiée (ex. `/micro-ouvert/media/<int:rep_id>/<str:kind>/`) qui vérifie **à chaque requête** les droits d'accès :
     - Auteur connecté (`request.user == rep.user`) → autorisé ;
     - Sinon : `rep.publie and (rep.consent_profil or rep.consent_accueil)` (ou `rep.publie and rep.consent_profil` selon la décision prise en Section 10) → autorisé ;
     - Sinon → `Http404`.
   - En production, déléguer le streaming et les requêtes `Range` (indispensables pour la lecture vidéo/audio HTML5 et le *seeking* sur Safari/iOS) à Nginx via **`X-Accel-Redirect`** vers une `location internal;` (sans jamais exposer le chemin directement !), avec :
     - `Cache-Control: private, no-store` (ou `private, no-cache, must-revalidate` pour les médias privés / révocables) ;
     - `X-Content-Type-Options: nosniff` ;
     - `Content-Security-Policy: default-src 'none'; sandbox`.
   - En local (`DEBUG=True`), utiliser `FileResponse` (avec support `Range` si besoin ou en-têtes `Cache-Control: private, no-store` et `X-Content-Type-Options: nosniff`).
2. **CONS-02 (`api_micro_ouvert_accueil`) :**
   - Selon la décision produit (Section 10), imposer `consent_profil=True` comme prérequis à `consent_accueil=True` (en base, en UI et dans `api_micro_ouvert_accueil` : `.filter(publie=True, consent_profil=True, consent_accueil=True)`).
   - Réduire ou supprimer `max-age=300` (ou passer à `no-cache` avec `ETag`) pour qu'un retrait de consentement soit immédiatement pris en compte.
3. **CONS-03 (nettoyage et suppression) :**
   - Dans `repondre_qdj`, supprimer les anciens fichiers (`video`, `thumbnail`, `audio`) du disque **après** commit de la transaction (`transaction.on_commit(...)`) lors d'un remplacement.
   - Ajouter une action de suppression (de la réponse entière et/ou du média vidéo/vocal seul) réservée à l'auteur, supprimant les fichiers sur disque.
4. **CONS-04 & CONS-05 :**
   - Passer `ReponseQDJ.consent_profil` à `default=False` dans le modèle (migration dédiée) et réévaluer le pré-cochage UI.
   - Dans `_ecrire_alma_contexte` et `_ecrire_qdj_dans_voute`, filtrer ou marquer explicitement `consent_profil` / `consent_accueil` dans le frontmatter et resynchroniser lors d'un changement via `api_micro_ouvert_consent`.

### 7.3 Protection des médias et robustesse
1. **MED-03 (Nginx `/media/`) :**
   - Ajouter systématiquement `add_header X-Content-Type-Options "nosniff" always;` et `add_header Content-Security-Policy "default-src 'none'; sandbox" always;` dans `almanak-media.conf`.
   - Ne pas appliquer `immutable` 30 jours sur des médias susceptibles d'être révoqués ; réserver un cache long uniquement aux assets publics immuables (avatars/bannières versionnés par UUID).
   - Automatiser ou vérifier la présence de `almanak-media.conf` dans le processus de déploiement.
2. **MED-04 (validation réelle vidéo/audio & nettoyage métadonnées) :**
   - Valider chaque vidéo et audio téléversé côté serveur avec `ffprobe` (déjà installé en local — vérifier présence en prod) : vérifier le conteneur réel, au moins un flux vidéo/audio valide, une durée maximale raisonnable et rejeter les fichiers non médias déguisés.
   - Nettoyer les métadonnées (EXIF / GPS / QuickTime tags) avec `ffmpeg -map_metadata -1 -c copy` (rapide, sans perte) ou ré-encodage normalisé MP4/H.264+AAC (faststart `-movflags +faststart`).
3. **MED-05 (stabilité) :**
   - Streaming de l'envoi vers Nextcloud (`with rep.video.open('rb') as f: requests.put(..., data=f)`) au lieu de `rep.video.read()` en RAM.
   - Ajuster le `--timeout` Gunicorn (ou exécuter les traitements FFmpeg en tâche asynchrone hors requête).

---

## 8. Tests à ajouter

> **Couverture actuelle constatée :**
> - `tests_micro_ouvert.py` (35 tests) couvre bien la circulation, les filtres, le mur, les visages et l'échappement XSS dans `questions.html` + une vérification statique partielle de `profil.html`.
> - `tests_medias.py` (21 tests) couvre les limites de taille, extensions `.html` sur `repondre_qdj`/`api_audio_upload`, `nom_discret`, `vignette_propre` et `almanak-media.conf`.
> - `tests_confidentialite.py` couvre `consent_profil=False` sur `/p/<u/>`, `/questions/`, `/messages/`, `hud(public=True)` et `api_micro_reagir`, ainsi que `api_audio_upload` privé par défaut.
> - `tests_collaborateur.py` offre un modèle de tests d'accès aux fichiers privés (`DepotTest`) absent pour Micro Ouvert.

| Problème | Test existant ? | Tests à ajouter | Comportement attendu | Risque si non corrigé |
|---|---|---|---|---|
| **XSS-01** | Non | `test_qdj_reponse_xss_echappee_et_csrf_requis` (vérifier absence de `rDiv.innerHTML +=` brut + rejet POST sans CSRF) | Le texte QDJ s'affiche en texte brut ; POST sans jeton CSRF refusé (403) | Exécution JS chez tous les membres/admins ouvrant `/profil/` |
| **XSS-02 / MED-02** | Partiel (`script.exe` en `octet-stream` uniquement) | `test_upload_html_ou_svg_deguise_en_jpeg_refuse` sur les 5 endpoints (`photo`, `photo-action`, `banniere`, `carrousel/photo`, `offre`) + `test_exif_gps_supprime` | Rejet HTTP 400 (ou ré-encodage Pillow échoué) pour tout `.html`/`.svg`/faux JPEG ; EXIF retiré des images valides | Stored Same-Origin XSS + fuite GPS des photos membres |
| **XSS-03** | Non | `test_brief_debrief_pas_de_innerhtml_brut` | Contenu Brief/Debrief échappé ou rendu via `textContent` | XSS via contenu Markdown ingéré dans la voûte |
| **XSS-04 / XSS-05** | Non | `test_admin_bidoo_prenom_apostrophe_sans_injection`, `test_revue_tri_url_echappee_et_schema_http` | Prénom avec apostrophe/script n'injecte pas de JS dans `onclick` ; URL non `http(s)` rejetée | XSS dans sessions admin / éditeur |
| **CONS-01 / MED-01** | Non (aucun test d'accès direct aux fichiers `/qdj/`) | `test_media_prive_inaccessible_aux_tiers`, `test_retrait_consentement_coupe_acces_media_et_en_tetes_cache` (visiteur, autre membre, auteur, avant/après retrait) | HTTP 404 pour visiteur/tiers quand privé ou révoqué ; HTTP 200 pour l'auteur ; `Cache-Control` sans `public, immutable` ; `X-Content-Type-Options: nosniff` | Contournement total du consentement par URL directe et persistance 30 j en cache |
| **CONS-02** | Non (`api_micro_ouvert_accueil` non testé) | `test_api_accueil_respecte_consent_profil_et_retrait` + `test_api_micro_cartes_cache_refus` + `test_api_consent_toggle` | Aucune exposition sur `/api/micro-ouvert/accueil/` si `consent_profil=False` (selon règle retenue) ; retrait reflété immédiatement | Fuite publique sur `neovillage.org` malgré case profil décochée |
| **CONS-03** | Non | `test_remplacement_video_supprime_ancien_fichier`, `test_suppression_reponse_supprime_medias` | L'ancien fichier est retiré du stockage après commit ; suppression supprime vidéo, audio et vignette | Médias anciens/supprimés conservés indéfiniment et exposés |
| **CONS-04** | Non | `test_modele_reponse_qdj_prive_par_defaut` | `ReponseQDJ.objects.create(...)` sans flag a `consent_profil=False` | Publication accidentelle par défaut lors de futurs développements |
| **CONS-05** | Non | `test_voute_respecte_ou_marque_consentement` | Les réponses privées ne sont pas mélangées sans statut privé dans `alma-contexte.md` / voûte | Réutilisation indue par Alma de confidences gardées pour soi |
| **CONS-06** | Non | `test_api_question_du_jour_requiert_connexion` | Redirection 302 ou 403 si anonyme | Fuite publique des réponses internes du tableau de bord |
| **MED-04** | Non (tests envoient `b"video"` / `b"audio"` fictifs) | `test_faux_mp4_contenu_html_refuse`, `test_video_metadonnees_gps_nettoyees` | Un fichier non média renommé `.mp4`/`.m4a` est refusé (400) ; métadonnées GPS retirées | Stockage de contenus arbitraires + fuite de géolocalisation |

---

## 9. Ordre de correction recommandé

1. **Lot 1 — Urgences XSS & uploads (impact immédiat, faible complexité, zéro migration) :**
   - Corriger **XSS-01** (`templates/profil.html:1063`, retirer `@csrf_exempt` sur `api_question_repondre`, protéger `api_question_du_jour`).
   - Corriger **XSS-02 / MED-02** (validation Pillow + ré-encodage + extension forcée sur les 5 endpoints images + suppression des fuites `str(e)`).
   - Corriger **XSS-03**, **XSS-04**, **XSS-05** et les points **DEF-01** (`profil.html`, `profil_public.html`, `admin_bidoo.html`, `revue_tri.html`).
   - Durcir `infrastructure/nginx/almanak-media.conf` (`X-Content-Type-Options: nosniff`, `Content-Security-Policy`, retrait de `immutable` 30 j pour les chemins sensibles).
2. **Lot 2 — Protection réelle des médias et respect strict du consentement (architecture) :**
   - Déplacer le stockage des médias Micro Ouvert hors `/media/` et servir via une vue Django autorisée + `X-Accel-Redirect` Nginx avec support `Range` et en-têtes `Cache-Control` adaptés (**CONS-01 / MED-01 / MED-03**).
   - Harmoniser la règle `consent_profil` / `consent_accueil` sur `api_micro_ouvert_accueil`, `api_micro_ouvert_consent`, le modèle (`default=False`) et l'UI (**CONS-02 / CONS-04**).
   - Implémenter le nettoyage des anciens fichiers au remplacement et la suppression complète d'une réponse/d'un média par son auteur (**CONS-03**).
   - Aligner `_ecrire_alma_contexte` et `_ecrire_qdj_dans_voute` sur le consentement (**CONS-05**).
3. **Lot 3 — Validation média avancée (FFprobe/FFmpeg) & robustesse :**
   - Valider réellement les vidéos/audios (octets magiques / `ffprobe`), nettoyer les métadonnées EXIF/GPS (`ffmpeg -map_metadata -1`), et passer l'upload vers la voûte en streaming sans `read()` complet en RAM (**MED-04 / MED-05**).
   - Ajouter la batterie complète de tests de non-régression (Section 8) et vérifier le timeout Gunicorn et le déploiement Nginx.

---

## 10. Questions nécessitant une décision humaine

Avant toute correction, les arbitrages produit/architecture suivants nécessitent ta validation :

1. **Lien entre « Visible sur mon profil public » et « Visible sur l'accueil Néovillage » (`CONS-02`) :**
   - Souhaites-tu rendre `consent_accueil` **strictement subordonné** à `consent_profil` (impossible d'apparaître sur l'accueil `neovillage.org` si « Visible sur mon profil public » est décoché — décocher le profil décoche automatiquement l'accueil), ou conserver deux cases indépendantes ?
2. **Opt-in vs opt-out à la première réponse (`CONS-04`) :**
   - Pour une première réponse dans Micro Ouvert, la case « Visible sur mon profil public » doit-elle être **décochée par défaut** (opt-in strict, plus protecteur sous la Loi 25) ou rester pré-cochée par défaut ?
3. **Règle d'accès aux médias Micro Ouvert (`CONS-01 / MED-01`) :**
   - Une vidéo/audio avec `consent_profil=True` doit-elle rester accessible aux **visiteurs non connectés** (pour les Portraits publics `/p/<username>/` et `/questions/` publics), tout en étant bloquée en HTTP 404 dès que `consent_profil=False`, ou réservée aux membres connectés ?
   - En production OVH, confirmes-tu que nous pourrons ajouter une `location internal;` Nginx (`X-Accel-Redirect`) pour streamer les vidéos/audios protégés avec prise en charge `Range` (lecture fluide iOS/Safari) ?
4. **Ancien widget « Question du jour » (`XSS-01 / CONS-06`) :**
   - Le widget `/api/question-du-jour/` (stockage `question_du_jour.json`) est-il toujours utilisé en production ou destiné à être remplacé par Micro Ouvert ? S'il reste actif, doit-il exiger une connexion (`@login_required`) ?
5. **Traitement vidéo serveur avec FFmpeg (`MED-04`) :**
   - `ffmpeg` et `ffprobe` sont-ils déjà installés sur le serveur de production OVH (ou autorises-tu leur utilisation en prod) pour la validation réelle des flux et le retrait des métadonnées GPS, ou faut-il prévoir une validation Python pure (magic bytes) en attendant ?
6. **Voûte Nextcloud et réponses privées (`CONS-05`) :**
   - Une réponse gardée « Visible par toi seulement » doit-elle quand même être copiée dans la voûte personnelle du membre (avec un champ frontmatter explicite `visibilite: privee` et exclue des résumés publics), ou ne pas être copiée du tout dans `alma-contexte.md` ?
