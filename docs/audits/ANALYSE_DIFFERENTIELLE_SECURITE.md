# Analyse différentielle de sécurité — Production (`main`) vs Micro Ouvert (`micro-ouvert-instagramable`)

**Phase :** Micro Ouvert — Phase 2.2  
**Date :** 2026-12-02  
**Référence production (locale Git) :** `main` / `origin/main` — commit `9238f46` (`2026-11-30`)  
**Branche auditée :** `micro-ouvert-instagramable` — commit `6a7df9e` (`2026-12-01`)  
**Rapport source :** `docs/audits/AUDIT_SECURITE_MICRO_OUVERT_PHASE_2.md`  
**Périmètre :** Audit statique Git uniquement (aucune modification de code, aucun changement de branche, aucun accès au serveur de production)

---

## 1. Synthèse de la divergence Git

`main` (`9238f46`) est l'ancêtre direct de `micro-ouvert-instagramable` (`6a7df9e`). Aucun commit présent sur `main` ne manque à la branche. La branche comporte **6 commits en avance** touchant **17 fichiers** :

| Commit | Date | Objet | Portée sécurité notable |
|---|---|---|---|
| `682e77c` (`confidentialite-profil`) | 2026-11-30 | `fix(profil): consentement respecté, réglages sans perte, liens vérifiés, cloisonnement` | Corrige de graves fuites `consent_profil=False` sur `/questions/`, `/p/<u/>`, `/messages/`, `hud()`, `api_micro_reagir`, `api_audio_upload` ; ajoute `_lien_sur()` anti-`javascript:` ; corrige le contournement POST de `CollaborateurMiddleware`. |
| `a346f8d` | 2026-11-30 | `feat(micro-ouvert): trois affiches qui circulent, voix du village en mosaïque, visionneuse ; paquet du profil corrigé` | Refonte complète de `templates/questions.html` (supprime le deck JS vulnérable aux XSS) ; ajoute `_ech()` dans le deck Micro Ouvert de `templates/profil.html`. |
| `2aab232` (`micro-ouvert-reparation`) | 2026-12-01 | `fix(micro-ouvert): premier vocal et première vidéo gardés, limites réelles, vignettes` | Crée `profiles/medias.py` (whitelists d'extensions, limites 100 Mo/20 Mo, `nom_discret`, `vignette_propre` Pillow) ; répare la sauvegarde de la 1re vidéo/vocal dans `repondre_qdj` ; passe `almanak-media.conf` de `10M` à `125M` ; passe la copie voûte en arrière-plan. |
| `03e7676` | 2026-12-01 | `merge(micro-ouvert): la réparation des vocaux et des vidéos rejoint la page refaite` | Fusion des deux chantiers précédents. |
| `ddd0775` | 2026-12-01 | `feat(micro-ouvert): les visages d'abord, studio du Vox Pop, dessin sur les textes longs (Q768)` | Met en avant les vidéos sur les affiches et le mur (tout en filtrant `consent_profil=True`). |
| `6a7df9e` (`HEAD`) | 2026-12-01 | `feat(micro-ouvert): répondre en un geste, la vidéo d'abord, qui verra la réponse` | Refonte de `templates/repondre_qdj.html` : vidéo par défaut + caméra mobile (`capture="user"`), formulation explicite « Visible par toi seulement ». |

**Résultat global immédiat :**
- **Aucune** des vulnérabilités critiques ou élevées du rapport Phase 2.1 n'a été créée de zéro par `micro-ouvert-instagramable` : **elles existent toutes déjà dans `main` (production)**.
- En revanche, **5 risques préexistants sont aggravés en exposition ou en impact opérationnel** par `micro-ouvert-instagramable` parce que la branche rend l'upload vidéo mobile jusqu'à 100 Mo réellement fonctionnel et central.
- À l'inverse, **5 vulnérabilités graves (dont 2 critiques) sont toujours actives en production sur `main` (`9238f46`) alors qu'elles sont déjà corrigées sur `micro-ouvert-instagramable`** (voir Section 4).

---

## 2. Tableau différentiel complet

Légende de la colonne **Origine probable** :
- **(1) Production (préexistante, inchangée)** : présente à l'identique dans `main` (`9238f46`).
- **(2) Introduite par Micro Ouvert** : absente de `main`, ajoutée par la branche.
- **(3) Préexistante en production, aggravée par Micro Ouvert** : présente dans `main`, mais sa surface d'exposition, sa fréquence ou son impact concret augmente avec les changements de la branche.
- **(4) Partiellement non confirmable côté serveur** : confirmée dans les dépôts Git, mais l'état effectif hors Git sur le serveur OVH ne peut pas être vérifié sans accès production.

| Vulnérabilité | Production (`main` `9238f46`) | Branche Micro Ouvert (`6a7df9e`) | Origine probable | Priorité |
|---|---|---|---|---|
| **XSS-01** — XSS stockée dans le widget « Question du jour » (`profil.html:1063`) + `@csrf_exempt` (`urls.py:395`) | **Confirmée (identique)** — `rDiv.innerHTML += ...` non échappé (`0462056` / `e6b2bac`) et `@csrf_exempt` (`ac8ed79`). | **Confirmée (identique)** — aucun des 6 commits ne modifie ce widget ni son API. | **(1) Production** (`ac8ed79`, `0462056`, `e6b2bac`) | **Critique (P0)** |
| **XSS-02** — Stored Same-Origin XSS via upload `.html`/`.svg` sur les 5 endpoints images (`content_type` client seul) | **Confirmée (identique, et même plus large)** — 5 endpoints images vulnérables (`bdccfc8`, `1fe281e`, `3c68ef8`, `663c343`, `1f2bed8`) + `repondre_qdj` sans contrôle d'extension sur `main`. | **Confirmée (identique sur les 5 endpoints images)** ; corrigée sur `repondre_qdj` / `api_audio_upload` par `2aab232`. | **(1) Production** (`bdccfc8`, `1fe281e`, `3c68ef8`, `663c343`, `1f2bed8`) | **Critique (P0)** |
| **XSS-03** — Injection `innerHTML` dans Brief du matin / Debrief du soir (`profil.html:1441,1451`) | **Confirmée (identique)** — `d.contenu.replace(/\n/g, '<br>')` injecté brut dans `innerHTML`. | **Confirmée (identique)** — non modifié par la branche. | **(1) Production** (`790d32b`, repris dans `e6b2bac`) | **Élevée (P1)** |
| **XSS-04** — Injection JS dans `onclick="copier('{{ b.prenom }}'...)"` (`admin_bidoo.html:161`) | **Confirmée (identique)** | **Confirmée (identique)** — non modifié par la branche. | **(1) Production** (`69ee097`) | **Moyenne (P2)** |
| **XSS-05** — `esc()` sans `"` et URL sans validation de schéma (`revue_tri.html:76,88`) | **Confirmée (identique)** | **Confirmée (identique)** — non modifié par la branche. | **(1) Production** (`ec64ac2`) | **Moyenne (P2)** |
| **CONS-01** — Accès public sans authentification aux médias Micro Ouvert (`/media/qdj/...`) malgré refus ou retrait de consentement | **Confirmée (pire sur l'obscurité et l'UI)** — stockage dans `/media/qdj/` sans `nom_discret` (`25478c8`, `12bab5a`, `06cdd75`) et fuites de `consent_profil=False` sur `/questions/` et `/p/<u/>`. | **Confirmée (aggravée en exposition réelle)** — `nom_discret` ajouté (`2aab232`), mais `/media/qdj/` reste public alors que `2aab232`, `ddd0775` et `6a7df9e` rendent l'upload vidéo/vocal opérationnel et promettent explicitement « Visible par toi seulement ». | **(3) Préexistante en production, aggravée par Micro Ouvert** (`25478c8`, `12bab5a`, `06cdd75` → aggravée par `2aab232`, `ddd0775`, `6a7df9e`) | **Critique (P0)** |
| **CONS-02** — Diffusion publique sur `/api/micro-ouvert/accueil/` (CORS `*`, cache 5 min) quand `consent_profil=False` et `consent_accueil=True` | **Confirmée (identique côté API)** — `api_micro_ouvert_accueil` (`12bab5a`) filtre uniquement `publie=True, consent_accueil=True`. | **Confirmée (identique côté API)** — `6a7df9e` a clarifié le texte UI sans modifier le filtrage ni le cache de l'API. | **(1) Production** (`12bab5a`) | **Élevée (P1)** |
| **CONS-03** — Anciens médias jamais supprimés du disque lors d'un remplacement dans `repondre_qdj` + absence de suppression utilisateur | **Confirmée (latente)** — `repondre_qdj` écrase `rep.video`/`rep.audio` sans `.delete()` (`25478c8`, `12bab5a`), mais un bug sur `main` empêchait déjà de sauvegarder la 1re vidéo/vocal. | **Confirmée (aggravée)** — `2aab232` répare l'enregistrement dès la 1re vidéo/vocal et ajoute `rep.thumbnail` (également jamais supprimé du disque au remplacement), rendant l'accumulation d'orphelins publics systématique. | **(3) Préexistante en production, aggravée par Micro Ouvert** (`25478c8`, `12bab5a` → aggravée par `2aab232`, `6a7df9e`) | **Élevée (P1)** |
| **CONS-04** — `consent_profil` en `default=True` (modèle) + case pré-cochée en UI (opt-out) | **Confirmée (identique)** — `default=True` dans `models.py` et `checked` par défaut dans `repondre_qdj.html` (`12bab5a`). | **Confirmée (maintenue)** — conservé dans `models.py` (`682e77c`) et `repondre_qdj.html` (`6a7df9e`, corrigé uniquement sur retour d'erreur). | **(1) Production** (`12bab5a`) | **Moyenne (P2)** |
| **CONS-05** — Copie des réponses privées dans Nextcloud (`_ecrire_qdj_dans_voute`, `_ecrire_alma_contexte`) sans marqueur `consent_*` | **Confirmée (identique)** — `f6ab017` et `e9795bb` n'écrivent aucun drapeau de consentement ; `api_micro_ouvert_consent` (`12bab5a`) ne resynchronise pas. | **Confirmée (identique)** — `2aab232` passe l'appel en arrière-plan (`en_arriere_plan`) sans changer le contenu écrit ni le filtrage. | **(1) Production** (`f6ab017`, `e9795bb`, `12bab5a`) | **Moyenne (P2)** |
| **CONS-06** — Ancienne API `/api/question-du-jour/` publique sans authentification ni consentement | **Confirmée (identique)** | **Confirmée (identique)** — non modifiée par la branche. | **(1) Production** (`ac8ed79`) | **Moyenne (P2)** |
| **MED-01** — Stockage des médias Micro Ouvert dans `/media/` public sans contrôle d'accès | **Confirmée** — `ReponseQDJ.video`/`audio`/`thumbnail` dans `MEDIA_ROOT` (`25478c8`, `12bab5a`, `06cdd75`). | **Confirmée (aggravée en volume/usage)** — `2aab232` répare l'upload vidéo/vocal jusqu'à 100 Mo et `6a7df9e` en fait le mode par défaut (« la vidéo d'abord ») sans déplacer le stockage hors `/media/`. | **(3) Préexistante en production, aggravée par Micro Ouvert** (`25478c8`, `12bab5a`, `06cdd75` → `2aab232`, `6a7df9e`) | **Critique (P0)** |
| **MED-02** — Absence de validation Pillow / extension sur les 5 endpoints images (couplée à XSS-02 + conservation EXIF/GPS) | **Confirmée (identique)** — uniquement `fichier.content_type` vérifié. | **Confirmée (identique)** — aucun des 5 endpoints images n'a été touché par la branche. | **(1) Production** (`bdccfc8`, `1fe281e`, `3c68ef8`, `663c343`, `1f2bed8`) | **Critique (P0)** |
| **MED-03** — Cache Nginx `public, immutable` 30 jours + absence de `nosniff` et CSP (`almanak-media.conf`) | **Confirmée dans Git (`06cdd75`)** — *configuration réelle active dans `/etc/nginx/` sur OVH non confirmable sans accès serveur*. | **Confirmée dans Git (aggravée)** — `2aab232` porte `client_max_body_size` de `10M` à `125M` sur le même bloc `location /media/` `public, immutable` 30 j sans ajouter `nosniff` ni séparer les médias révocables. | **(3) + (4) Préexistante dans Git, aggravée par `2aab232` ; conf Nginx effective en prod non confirmable hors Git** | **Élevée (P1)** |
| **MED-04** — Validation vidéo/audio sans vérification binaire/`ffprobe` + conservation métadonnées GPS/EXIF | **Confirmée (pire sur les extensions)** — sur `main`, `repondre_qdj` n'a **aucune** validation (ni extension, ni taille) et `api_audio_upload` accepte si MIME **ou** extension matche (`12bab5a`). Aucun retrait GPS. | **Confirmée (améliorée sur l'extension, aggravée sur l'exposition GPS mobile)** — `2aab232` ajoute une liste blanche d'extensions (`profiles/medias.py`) et nettoie les vignettes via Pillow, mais ne vérifie pas le contenu binaire vidéo/audio et conserve les métadonnées GPS alors que `6a7df9e` active la caméra mobile (`capture="user"`). | **(3) Préexistante en production (réduite côté extensions, aggravée côté vidéo mobile/GPS par `2aab232` et `6a7df9e`)** | **Élevée (P1)** |
| **MED-05** — Timeout Gunicorn 30 s, `rep.video.read()` 100 Mo en RAM, dérive `almanak-media.conf`, fuites `str(e)` | **Confirmée (partiellement latente)** — `gunicorn.service` (`897541b`), `rep.video.read()` (`f6ab017`), `str(e)` (`bdccfc8`, `1fe281e`) existent déjà, mais `almanak-media.conf` limitait les uploads à `10M`. | **Confirmée (aggravée)** — le passage à `125M` (`2aab232`) et la réparation vidéo rendent le timeout 30 s et le pic RAM 100 Mo par thread concrètement atteignables. | **(3) Préexistante en production, aggravée par Micro Ouvert** (`897541b`, `f6ab017` → `2aab232`) | **Moyenne (P2)** |
| **DEF-01** — Durcissement résiduel (`photo_url` non `_ech()`, `onclick` dans `profil_public.html`, `MOI`, `_esc()`) | **Pire sur `main`** — le deck Micro Ouvert de `profil.html` et `questions.html` avait une XSS stockée directe (`60afe8b`). | **Largement réduite** — `a346f8d` a corrigé le texte du deck dans `profil.html` et refait `questions.html` ; ne restent que des durcissements en profondeur. | **(1) Production (réduite par `a346f8d`)** | **Faible (P3)** |

---

## 3. Vérification détaillée par vulnérabilité (nuances de code `main` vs `HEAD`)

1. **XSS-01 (`templates/profil.html` & `config/urls.py`) :** Les lignes 1055–1066 de `templates/profil.html` (sur `main`) et 1059–1067 (sur `HEAD`) sont rigoureusement identiques (décalage de 5 lignes dû à l'ajout de `_ech()` plus bas dans `a346f8d`). `config/urls.py` n'a pas du tout été modifié entre `main` et `HEAD` (0 ligne de diff).
2. **XSS-02 / MED-02 (`profiles/views.py` & `profiles/collaborateurs.py`) :** Les 5 fonctions (`api_photo_upload`, `api_photo_action_upload`, `api_banniere_upload`, `api_carrousel_photo_upload`, `offre`) sont **strictement identiques** entre `main` et `HEAD`. En revanche, sur `main`, `repondre_qdj` présentait en plus un 6e vecteur encore plus ouvert (aucune validation d'extension ni de MIME sur `video`/`audio` lors d'une mise à jour), qui a été fermé sur la branche par `2aab232` (`profiles/medias.py`).
3. **XSS-03, XSS-04, XSS-05 :** Fichiers/blocs strictement identiques entre `main` et `HEAD` (`admin_bidoo.html` et `revue_tri.html` ne figurent pas dans les 17 fichiers modifiés ; les fonctions `chargerBrief`/`chargerDebrief` de `profil.html` sont intactes).
4. **CONS-01 / MED-01 et MED-03 :**
   - Sur `main`, le bloc Nginx `almanak-media.conf` (`06cdd75`) servait déjà `/media/` avec `expires 30d; add_header Cache-Control "public, immutable";` et sans `X-Content-Type-Options: nosniff`, mais avec `client_max_body_size 10M;` (principalement pensé pour les photos/bannières de profil).
   - Sur `micro-ouvert-instagramable`, `2aab232` a ajouté `nom_discret()` (UUID) — ce qui est un progrès face aux noms de fichiers devinables de `main` — mais a étendu ce même bloc public `immutable 30d` à `125M` pour absorber les vidéos 100 Mo et vocaux 20 Mo, tandis que `6a7df9e` promet désormais clairement à l'utilisateur « Visible par toi seulement » quand les cases de consentement sont décochées. Le décalage entre la promesse de confidentialité et le stockage public devient donc beaucoup plus critique sur la branche.
5. **CONS-02 :** `api_micro_ouvert_accueil` et `api_micro_ouvert_consent` (`12bab5a`) sont **strictement identiques** entre `main` et `HEAD`.
6. **CONS-03 :** Sur `main`, `repondre_qdj` (`25478c8`, `12bab5a`) ne supprimait pas les anciens fichiers `video`/`audio`, mais le champ `thumbnail` n'était pas alimenté par `repondre_qdj` et la 1re création ignorait `video`/`audio`. Sur la branche, `2aab232` corrige la 1re création et alimente `rep.thumbnail` (en vidant le champ `rep.thumbnail = ... or ''` lors d'une nouvelle vidéo), sans jamais appeler `.delete(save=False)` sur les anciens fichiers : trois catégories de fichiers orphelins (`video`, `thumbnail`, `audio`) s'accumulent désormais dans `/media/qdj/`.
7. **MED-04 et MED-05 :**
   - `2aab232` apporte un progrès net sur la validation d'extensions (`EXT_VIDEO`, `EXT_AUDIO`) et le nettoyage Pillow des vignettes, mais n'ajoute ni validation binaire/`ffprobe` ni suppression des métadonnées EXIF/GPS vidéo.
   - `6a7df9e` place la vidéo en premier onglet par défaut et active `capture="user"` sur mobile, ce qui va fortement accroître les vidéos tournées au domicile des membres (et donc l'exposition GPS si non nettoyée).
   - Le passage à 100 Mo par vidéo rend concrètement exploitables/déclenchables le timeout Gunicorn par défaut (30 s) et la lecture complète en mémoire `rep.video.read()` dans `_ecrire_qdj_dans_voute`.
8. **Points non confirmables sans accès au serveur OVH (catégorie 4) :**
   - Contenu effectif de `/etc/nginx/sites-available/almanak` (et d'éventuels en-têtes globaux `nginx.conf` comme `nosniff` ou `client_max_body_size`), car `infrastructure/scripts/deploy.sh` ne déploie pas `almanak-media.conf`.
   - Présence et version de `ffmpeg`/`ffprobe` sur le serveur de production OVH.
   - État exact du dernier déploiement exécuté sur OVH par rapport à `origin/main` (`9238f46`).

---

## 4. Vulnérabilités graves encore présentes en production (`main` `9238f46`) mais déjà corrigées sur la branche

Cette analyse différentielle met en évidence **5 vulnérabilités majeures toujours actives sur `main` (`9238f46`)**, qui n'apparaissaient pas comme vulnérables dans le rapport Phase 2.1 parce que les commits `682e77c`, `a346f8d` et `2aab232` les ont déjà corrigées sur `micro-ouvert-instagramable` :

| ID | Gravité sur `main` | Description sur `main` (`9238f46`) | Corrigée sur la branche par |
|---|---|---|---|
| **PROD-01** | **Critique** | **XSS stockée dans le deck Micro Ouvert** de `templates/profil.html` (lignes 1105–1120) **et** de `templates/questions.html` : `carte.question`, `carte.reponse`, `carte.auteur`, `carte.village`, `carte.casquettes` injectés sans échappement dans `el.innerHTML` (`60afe8b`). | `a346f8d` (suppression du deck de `questions.html` + `_ech()` dans `profil.html`) |
| **PROD-02** | **Critique** | **Upload sans aucune validation dans `repondre_qdj`** : sur mise à jour (`if not created:`), `video` et `audio` sont sauvegardés dans `/media/qdj/` sans vérification d'extension, de MIME ni de taille (`25478c8`, `12bab5a`) → upload `.html`/`.svg` possible directement. | `2aab232` (`profiles/medias.py`) |
| **PROD-03** | **Élevée** | **XSS via liens `javascript:` sur `/p/<username>/`** : `profil_public` et `reglages` n'appliquent aucun filtrage de schéma URL sur `profile.liens`. | `682e77c` (`_lien_sur()`) |
| **PROD-04** | **Élevée** | **Fuites massives de `consent_profil=False`** : sur `main`, `/questions/`, `/p/<username>/` (`reponses_qdj` + `hud`), `/messages/<username>/` et `api_micro_reagir` ne filtrent pas `consent_profil=True`, et `api_audio_upload` force `consent_profil=True` par défaut. | `682e77c` |
| **PROD-05** | **Moyenne** | **Contournement du cloisonnement collaborateur** : `CollaborateurMiddleware` ne vérifie que `request.GET["section"]` sur `/reglages/`, pas `request.POST["section"]` (permettant à un collaborateur de modifier `ma_voute`, `nextcloud` ou `widgets`). | `682e77c` |

---

## 5. Conclusions et recommandations stratégiques

### 5.1 Risques déjà présents en production (`main`)
La production (`main` `9238f46`) est aujourd'hui **plus exposée que la branche de travail** :
- Elle cumule les 3 risques critiques (`XSS-01`, `XSS-02 / MED-02`, `CONS-01 / MED-01`), les risques élevés (`XSS-03`, `CONS-02`, `MED-03`, `MED-04`) et moyens (`XSS-04`, `XSS-05`, `CONS-04`, `CONS-05`, `CONS-06`) identifiés en Phase 2.1,
- **PLUS** les 5 vulnérabilités `PROD-01` à `PROD-05` (dont la XSS stockée du deck Micro Ouvert dans `profil.html` et `questions.html`, la XSS `javascript:` sur les liens de profil et les fuites de `consent_profil=False`).

### 5.2 Risques propres à notre développement (`micro-ouvert-instagramable`)
Notre branche **n'introduit aucune nouvelle faille de conception**, et corrige déjà 5 failles majeures de `main`. Toutefois, elle **fait passer 5 risques préexistants d'un état latent/limité à un état pleinement exploitable ou à fort impact** :
1. **CONS-01 / MED-01** : la promesse « Visible par toi seulement » + vidéo mobile activée rend inacceptable le stockage dans `/media/` public.
2. **MED-03** : le passage à `125M` sur le bloc `/media/` `immutable 30d` verrouille les médias révoqués en cache pendant un mois.
3. **CONS-03** : l'ajout des vignettes et la réparation du 1er upload vidéo/vocal génèrent des fichiers orphelins publics à chaque remplacement.
4. **MED-04** : le mode « vidéo d'abord » (`capture="user"`) augmente directement le risque de fuite de coordonnées GPS dans les vidéos mobiles.
5. **MED-05** : les vidéos jusqu'à 100 Mo exposent concrètement Gunicorn au timeout 30 s et aux pics RAM de `rep.video.read()`.

### 5.3 Corrections à traiter avant tout nouveau déploiement

**Priorité absolue — Avant tout déploiement (y compris pour sécuriser la production existante) :**
1. **XSS-01** : remplacer `rDiv.innerHTML += ...` par du DOM sécurisé (`textContent`) dans `templates/profil.html:1063`, retirer `@csrf_exempt` de `api_question_repondre` et protéger `api_question_du_jour` (ou décommissionner ce widget).
2. **XSS-02 / MED-02** : valider et ré-encoder avec Pillow (format + extension forcée + retrait EXIF/GPS) les 5 endpoints images (`api_photo_upload`, `api_photo_action_upload`, `api_banniere_upload`, `api_carrousel_photo_upload`, `offre`) et retirer les fuites `str(e)`.
3. **XSS-03, XSS-04, XSS-05** : éliminer `innerHTML` brut sur Brief/Debrief (`profil.html`), remplacer `onclick` interpolé dans `admin_bidoo.html`, sécuriser `revue_tri.html`.
4. **En-têtes Nginx `/media/`** : ajouter `X-Content-Type-Options: nosniff` et `Content-Security-Policy: default-src 'none'; sandbox` dans `almanak-media.conf` (et les reporter sur le serveur OVH).
5. **Déployer les correctifs déjà présents dans `682e77c` + `a346f8d`** (qui ferment `PROD-01` à `PROD-05` encore actifs en prod).

**Bloquant avant déploiement complet de la refonte vidéo Micro Ouvert (`micro-ouvert-instagramable`) :**
6. **CONS-01 / MED-01 / MED-03** : sortir les médias Micro Ouvert de `/media/` vers un stockage protégé servi par vue autorisée + `X-Accel-Redirect` Nginx (avec support `Range` et `Cache-Control` compatible révocation, sans `immutable 30d`).
7. **CONS-02** : aligner `api_micro_ouvert_accueil` sur la règle de consentement choisie et éliminer le cache public 5 min post-retrait.
8. **CONS-03** : supprimer les anciens fichiers (`video`, `thumbnail`, `audio`) du disque au remplacement (`on_commit`) et offrir une suppression utilisateur.
9. **MED-04 & MED-05** : validation binaire réelle (`ffprobe` / magic bytes) + suppression des métadonnées GPS + streaming vers la voûte (sans `read()` 100 Mo en RAM) + ajustement timeout Gunicorn.

### 5.4 Décisions architecturales nécessaires pour le remaillage

Avant de lancer les corrections et de préparer le remaillage vers `main`, les décisions suivantes doivent être arrêtées :

1. **Stratégie de remaillage en deux paliers vs un seul lot :**
   - *Option recommandée :* préparer d'abord un **lot sécurité urgent** (intégrant `682e77c` + les correctifs rapides `XSS-01` à `XSS-05`, `MED-02` et les en-têtes Nginx) pour fermer immédiatement les failles critiques actives en production (`PROD-01..05` + `XSS-01..03`), puis finaliser sur `micro-ouvert-instagramable` le **lot architecture médias protégés** (`CONS-01/02/03`, `MED-01/03/04/05`) avant de fusionner la refonte vidéo dans `main`.
2. **Architecture de service des médias Micro Ouvert (et migration des médias déjà en prod) :**
   - Valider l'adoption du couple **stockage hors `/media/` + vue Django + `X-Accel-Redirect` Nginx (`location internal;`)** avec support `Range` (nécessaire pour la lecture vidéo iOS/Safari), et prévoir un script/commande de migration des fichiers déjà présents dans `/opt/almanak/data/media/qdj/` en production.
3. **Règle métier de consentement :**
   - Trancher définitivement : (a) subordination de `consent_accueil` à `consent_profil`, (b) opt-in strict (`default=False`, case non pré-cochée) vs opt-out, et (c) accès aux médias `consent_profil=True` par les visiteurs anonymes vs membres connectés seulement.
4. **Dépendance serveur FFmpeg/FFprobe en production OVH :**
   - Confirmer si `ffmpeg`/`ffprobe` peuvent être utilisés en production pour la validation des flux et le retrait des métadonnées GPS (`-map_metadata -1 -c copy`), et si l'on reste sur une exécution synchrone légère ou un worker asynchrone.
5. **Sort de l'ancien widget « Question du jour » (`/api/question-du-jour/`) :**
   - Décider s'il est maintenu (donc sécurisé : auth + CSRF + DOM sans `innerHTML`) ou retiré au profit de Micro Ouvert afin d'éviter la coexistence de deux systèmes de questions aux règles de confidentialité divergentes.
