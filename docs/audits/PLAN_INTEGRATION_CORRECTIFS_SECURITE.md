# Plan d'intégration des correctifs de sécurité — Micro Ouvert

**Phase :** Micro Ouvert — Phase 2.3  
**Date :** 2026-12-02  
**Référence production (`main` / `origin/main`) :** `9238f46` (`2026-11-30`)  
**Branche de travail (`micro-ouvert-instagramable`) :** `6a7df9e` (`2026-12-01`)  
**Rapports sources :**
- `docs/audits/AUDIT_SECURITE_MICRO_OUVERT_PHASE_2.md` (Phase 2.1)
- `docs/audits/ANALYSE_DIFFERENTIELLE_SECURITE.md` (Phase 2.2)

**Périmètre :** Planification technique et audit Git uniquement — **aucune modification de code, aucun merge, cherry-pick, rebase, commit, push, déploiement ni accès au serveur de production**.

---

## Rappel du graphe Git réel (`main` → `HEAD`)

```text
* 6a7df9e (HEAD -> micro-ouvert-instagramable) feat(micro-ouvert): répondre en un geste, la vidéo d'abord, qui verra la réponse
* ddd0775 feat(micro-ouvert): les visages d'abord, studio du Vox Pop, dessin sur les textes longs (Q768)
*   03e7676 merge(micro-ouvert): la réparation des vocaux et des vidéos rejoint la page refaite
|\
| * 2aab232 (micro-ouvert-reparation) fix(micro-ouvert): premier vocal et première vidéo gardés, limites réelles, vignettes
* | a346f8d feat(micro-ouvert): trois affiches qui circulent, voix du village en mosaïque, visionneuse ; paquet du profil corrigé
|/
* 682e77c (confidentialite-profil) fix(profil): consentement respecté, réglages sans perte, liens vérifiés, cloisonnement
* 9238f46 (main, origin/main) feat(voutes): les voûtes passent par almanak-bot, jamais par le compte admin (Q737)
```

**Faits structurels confirmés :**
- `main` (`9238f46`) est le parent direct de `682e77c` : aucun commit de `main` ne manque à la branche.
- **Aucune migration Django** n'existe dans toute la plage `9238f46..6a7df9e`.
- La branche se compose de deux chantiers très différents :
  1. Un correctif de confidentialité/sécurité pur (`682e77c`), directement empilé sur `main`.
  2. Un chantier hybride (`a346f8d`) suivi d'une refonte médias/UX complète (`2aab232`, `03e7676`, `ddd0775`, `6a7df9e`).

---

## 1. Correctifs exacts des commits `682e77c` et `a346f8d`

### 1.1 Commit `682e77c` (`confidentialite-profil`) — 100 % sécurité, confidentialité et intégrité

- **Parent :** `9238f46` (`main` direct) → intégrable en **fast-forward pur** sur `main` (0 conflit, 0 migration).
- **Volume réel :** 8 fichiers modifiés, `+300 / -47` lignes (dont `+217` lignes de tests dans `profiles/tests_confidentialite.py`).

**Correctifs exacts contenus dans le diff de `682e77c` :**

1. **Cloisonnement collaborateur sur `/reglages/` (`PROD-05`) :**
   - `profiles/middleware.py` : ajout de `"carrousel"` dans `SECTIONS_REGLAGES` (ligne 40) et inspection simultanée de `request.GET.get("section", "")` **et**, en `POST`, de `request.POST.get("section", "")` (lignes 63–67). Empêche un collaborateur de soumettre `section=ma_voute`, `nextcloud` ou `widgets` sur `/reglages/?section=agence`.
2. **Validation de schéma d'URL anti-`javascript:` (`PROD-03`) :**
   - `profiles/views.py` : ajout de `_lien_sur(lien)` (lignes 209–221) autorisant uniquement `http` / `https` avec `hostname` présent et rejetant tout caractère de contrôle (`ord(c) <= 32`). Appliqué à l'enregistrement dans `reglages` (lignes 1005–1008, avec message flash d'erreur) **et** en défense en profondeur à l'affichage dans `profil_public` (ligne 471).
3. **Filtrage de `consent_profil=True` sur les vues et compteurs publics (`PROD-04`) :**
   - `profiles/views.py` : filtrage `consent_profil=True` ajouté dans `profil_public` (`reponses_qdj`, ligne 412), `conversation` (`reponses_qdj`, ligne 771), `questions` (`visibles = Q(consent_profil=True)` étendu à `Q(user=request.user)` pour l'auteur connecté, lignes 1066–1070 ; `counts` filtré ligne 1084) et `api_micro_reagir` (ligne 1251, renvoie 404 sur une réponse privée).
   - `profiles/models.py` : signature `UserProfile.hud(self, public=False)` (lignes 100–124) filtrant `nb_qdj` sur `consent_profil=True` et excluant `nb_conversations` lorsque `public=True`. Commentaire seul sur `ReponseQDJ.consent_profil` (ligne 241, aucune migration).
   - `templates/profil_public.html` (lignes 659–666) : retrait de l'affichage du compteur `Conversations` (`c=hud.nb_conversations`).
   - `templates/questions.html` (ligne 1276, ancien template) : ajout du badge `🔒 Visible par toi seulement` quand `not rep.consent_profil`.
   - `templates/repondre_qdj.html` (lignes 340 et 367, ancien template) : clarification du texte d'aide sur la portée de `consent_profil`.
4. **Vocal privé par défaut sur `api_audio_upload` (`PROD-04`) :**
   - `profiles/views.py` (lignes 1341–1349) : retrait de `'consent_profil': True` dans `defaults`, suppression de `rep.publie = True` forcé, et lecture explicite de `request.POST.get('consent_profil') == '1'` et `consent_accueil == '1'` (un nouveau vocal ne réutilise plus un ancien accord).
5. **Prévention de perte silencieuse des réglages `engagements` / `liens` / `carrousel` :**
   - `profiles/views.py` : ajout de `_liste_json(request, champ, actuelle)` (lignes 224–232) conservant l'existant si le JSON est absent/invalide ; séparation de `elif section == "carrousel":` (lignes 1017–1022) hors de `section == "agence"` ; passage de `engagements_json` et `liens_json` sérialisés en JSON valide au template (lignes 1037–1038).
   - `templates/reglages.html` : liaison des champs cachés sur `{{ engagements_json }}` / `{{ liens_json }}` (lignes 268, 275) et bascule du 2e formulaire sur `<input type="hidden" name="section" value="carrousel">` (lignes 312–318).
6. **Couverture de tests dédiée :**
   - `profiles/tests_confidentialite.py` (`+217` lignes) : 6 classes (`ConsentementTest`, `VocalTest`, `ReglagesTest`, `LiensTest`, `ConversationsTest`, `CloisonnementTest`).

---

### 1.2 Commit `a346f8d` — Commit HYBRIDE (correctifs sécurité/API + refonte complète de `/questions/`)

- **Parent :** `682e77c`.
- **Volume réel :** 8 fichiers modifiés, `+625 / -1647` lignes (0 migration).
- **Constat déterminant :** `a346f8d` **ne doit pas être cherry-pické en bloc** si l'objectif est d'intégrer uniquement les correctifs de sécurité sur `main` sans embarquer la nouvelle page `/questions/`. Il se décompose en deux parties strictement séparables :

#### Partie A — Correctifs sécurité & API extractibles indépendamment de la refonte UI
1. **Échappement XSS du deck Micro Ouvert dans `templates/profil.html` (`PROD-01` côté profil) :**
   - `templates/profil.html` (lignes 1090–1140, `+12 / -7`) : ajout de `function _ech(t)` échappant `& < > " '`, application dans `_creerCarteEl()` sur `carte.question`, `carte.reponse`, `carte.citation`, `carte.auteur`, `carte.village`, `carte.casquettes` et `_initiales(carte.auteur)`, et correction de l'ordre d'empilement du deck (`for (let i = idx; i <= Math.min(idx + 2, cartes.length - 1); i++)`, ligne 1143).
2. **Corrections API des résonances dans `profiles/views.py` :**
   - `api_micro_cartes` (ligne 1268) : remplace `c.resonances.count()` par `c.resonances.filter(type='resonance').count()` (les `passe` ne comptent plus comme des résonances).
   - `api_micro_reagir` (lignes 1285–1301) : validation stricte de `action in ('resonance', 'passe', 'retirer')`, rejet HTTP 400 (`Action inconnue`) sur toute autre valeur, passage de `get_or_create` à `update_or_create` (permet de résonner après avoir passé) et prise en charge de `'retirer'` via `.delete()`.
3. **Tests unitaires correspondants dans `profiles/tests_micro_ouvert.py` :**
   - Classes `ResonanceTest` (4 tests) et `PaquetDuProfilTest` (1 test statique vérifiant `_ech(` et l'ordre de pile dans `templates/profil.html`).

#### Partie B — Refonte UI / fonctionnelle de `/questions/` (couplée, non requise pour un hotfix sécurité)
- Création de `profiles/affiches.py` (35 lignes) et `templates/micro_ouvert/_motif.html` (41 lignes).
- Réécriture de `questions()` dans `profiles/views.py` (lignes 1058–1172) avec `_nom_public()`, `_sans_orphelin()`, `tetes`, `circulation`, `mes_reponses`.
- Remplacement intégral de `templates/questions.html` (`1907` lignes de diff : suppression de l'ancien feed + deck JS et création de la mosaïque/affiches/visionneuse).
- Renommage cosmétique « Questions du jour » → « Micro ouvert » dans `templates/messages.html` (lignes 550, 561) et `templates/profil_public.html` (lignes 917, 962).
- Classes `CirculationTest` (3 tests) et `PageTest` (11 tests) dans `profiles/tests_micro_ouvert.py`.

#### Point critique révélé par l'analyse des diffs : faille résiduelle `PROD-01` sur `templates/questions.html`
> **Attention :** `a346f8d` ne corrige la XSS stockée du deck Micro Ouvert dans `templates/questions.html` **qu'en supprimant l'ancien template**. À l'état `682e77c` (et donc si l'on n'intègre que la Partie A de `a346f8d` sur `main`), l'ancien `templates/questions.html` contient **toujours** la XSS stockée aux **lignes 1482–1525** :
> - `function _creerCarteEl(carte)` (lignes 1482–1510) injecte sans échappement `${carte.question}`, `${carte.reponse || carte.citation || ''}`, `${carte.auteur}`, `${carte.village}`, `${c}` (casquettes) et `_initiales(carte.auteur)` dans `el.innerHTML` (ligne 1490).
> - `_afficherDeck()` conserve la boucle inversée à la ligne 1525 (`for (let i = Math.min(idx + 2, cartes.length - 1); i >= idx; i--)`).
>
> **Conséquence :** Si `main` reçoit la Partie A de `a346f8d` sans la Partie B, un patch chirurgical de 15 lignes ajoutant `_ech()` dans `templates/questions.html:1482-1525` est **obligatoire** pour fermer entièrement `PROD-01`.

---

## 2. Fichiers et blocs concernés

### 2.1 Blocs exacts des commits `682e77c` et `a346f8d`

| Commit / Partie | Fichier | Lignes exactes (dans le commit) | Bloc / Fonction | Vulnérabilité / But |
|---|---|---|---|---|
| `682e77c` | `profiles/middleware.py` | 40, 63–67 | `SECTIONS_REGLAGES`, `CollaborateurMiddleware` | `PROD-05` (cloisonnement POST `/reglages/`) |
| `682e77c` | `profiles/models.py` | 100–124, 241 | `UserProfile.hud(public=False)`, commentaire `consent_profil` | `PROD-04` (compteurs publics) — 0 migration |
| `682e77c` | `profiles/views.py` | 209–232 | `_lien_sur()`, `_liste_json()` | `PROD-03` (anti-`javascript:`) + intégrité JSON |
| `682e77c` | `profiles/views.py` | 412, 471, 474 | `profil_public()` | `PROD-03`, `PROD-04` |
| `682e77c` | `profiles/views.py` | 771 | `conversation()` | `PROD-04` |
| `682e77c` | `profiles/views.py` | 1004–1025, 1037–1038 | `reglages()` (`agence`, `carrousel`, `*_json`) | `PROD-03` + préservation `engagements`/`liens` |
| `682e77c` | `profiles/views.py` | 1066–1070, 1084 | `questions()` (`visibles`, `counts`) | `PROD-04` |
| `682e77c` | `profiles/views.py` | 1251 | `api_micro_reagir()` (`consent_profil=True`) | `PROD-04` |
| `682e77c` | `profiles/views.py` | 1341–1349 | `api_audio_upload()` (privé par défaut) | `PROD-04` |
| `682e77c` | `templates/profil_public.html` | 659–666 | Bloc `.portrait-stats` | Retrait `nb_conversations` |
| `682e77c` | `templates/questions.html` | 1276 | Carte réponse (ancien template) | Badge `🔒 Visible par toi seulement` |
| `682e77c` | `templates/reglages.html` | 268, 275, 312–318 | Inputs JSON + formulaire `section="carrousel"` | Intégrité réglages + cloisonnement |
| `682e77c` | `templates/repondre_qdj.html` | 340, 367 | Textes d'aide visibilité (ancien template) | Clarté consentement |
| `682e77c` | `profiles/tests_confidentialite.py` | 1–217 | 6 classes de tests | Non-régression `682e77c` |
| `a346f8d` (Partie A) | `templates/profil.html` | 1090–1140 | `_ech()`, `_creerCarteEl()`, boucle deck | `PROD-01` (côté `/profil/`) |
| `a346f8d` (Partie A) | `profiles/views.py` | 1268, 1285–1301 | `api_micro_cartes()`, `api_micro_reagir()` | Validation stricte `action` + comptage résonances |
| `a346f8d` (Partie A) | `profiles/tests_micro_ouvert.py` | Classes `ResonanceTest`, `PaquetDuProfilTest` | 5 tests API + script profil | Non-régression Partie A |
| `a346f8d` (Partie B) | `profiles/affiches.py`, `templates/micro_ouvert/_motif.html`, `profiles/views.py:1058-1172`, `templates/questions.html`, `templates/messages.html`, `templates/profil_public.html` | Refonte complète | Affiches, mosaïque, visionneuse, libellés | Refonte UI (hors hotfix sécurité) |

### 2.2 Blocs exacts des correctifs de sécurité complémentaires (Audits Phase 2.1 & 2.2)

| ID | Fichier | Lignes (`main` `9238f46` / `HEAD` `6a7df9e`) | Bloc concerné | Migration ? |
|---|---|---|---|---|
| **PROD-01 (résiduel)** | `templates/questions.html` | 1482–1525 (à `682e77c`) / *supprimé à `HEAD`* | `_creerCarteEl()` et `_afficherDeck()` | Non |
| **PROD-02** | `profiles/views.py` | 1110–1160 (`main`) / 1185–1267 (`HEAD`, corrigé par `2aab232`) | `repondre_qdj()` et `api_audio_upload()` | Non |
| **XSS-01 / CONS-06** | `templates/profil.html` | 1055–1066 (`main`) / 1059–1067 (`HEAD`) | `rDiv.innerHTML += ...` (widget QDJ) | Non |
| **XSS-01 / CONS-06** | `config/urls.py` | 386–416 (identique `main` & `HEAD`) | `api_question_du_jour`, `api_question_repondre` (`@csrf_exempt`) | Non |
| **XSS-02 / MED-02** | `profiles/views.py` | 496–590 (identique `main` & `HEAD`) | `api_photo_upload`, `api_photo_action_upload`, `api_banniere_upload`, `api_carrousel_photo_upload` | Non |
| **XSS-02 / MED-02** | `profiles/collaborateurs.py` | 209–213, 233 (identique `main` & `HEAD`) | `offre()` (upload image + mention limite 10 Mo) | Non |
| **XSS-03** | `templates/profil.html` | 1436, 1446 (`main`) / 1441, 1451 (`HEAD`) | `chargerBrief()` / `chargerDebrief()` (`innerHTML`) | Non |
| **XSS-04** | `templates/admin_bidoo.html` | 161 (identique `main` & `HEAD`) | `onclick="copier('{{ b.prenom }}'...)"` | Non |
| **XSS-05** | `templates/revue_tri.html` | 76, 88 (identique `main` & `HEAD`) | `esc(s)` sans `"` + `href` non validé ; `territories/views.py:161-192` | Non |
| **DEF-01** | `templates/profil.html`, `templates/profil_public.html` | `profil.html:1004,1104,1107,1299-1301` ; `profil_public.html:609,740,889,895,1141` | `MOI`, `carte.photo_url`, `_esc`, `onclick` médias | Non |
| **CONS-02** | `profiles/views.py` | 1335–1388 (`main`) / 1362–1417 (`HEAD`) | `api_micro_ouvert_accueil()` (`max-age=300`, filtre `consent_profil`), `api_micro_ouvert_consent()` | Non |
| **CONS-01 / MED-01** | `config/settings.py`, `profiles/models.py`, `profiles/views.py`, `config/urls.py`, `templates/*` | `settings.py:99-100,149-151` ; `models.py:236-238` ; nouvelle vue protégée + `X-Accel-Redirect` | Stockage `MICRO_OUVERT_ROOT` hors `/media/` et routage contrôlé | **Oui** (si changement `storage`/`FileSystemStorage` sur `ReponseQDJ`) |
| **CONS-03** | `profiles/views.py` | 1238–1244 (`HEAD`) | `repondre_qdj()` (suppression anciens fichiers `on_commit` + suppression utilisateur) | Non |
| **CONS-04** | `profiles/models.py`, `templates/repondre_qdj.html` | `models.py:241` ; `repondre_qdj.html:108-122` (`HEAD`) | `consent_profil = BooleanField(default=False)` + opt-in UI | **Oui** (`AlterField` réversible) |
| **CONS-05** | `profiles/views.py` | 70–120, 153–210, 1401–1417 (`HEAD`) | `_ecrire_qdj_dans_voute`, `_ecrire_alma_contexte`, `api_micro_ouvert_consent` | Non |
| **MED-03** | `infrastructure/nginx/almanak-media.conf` | 1–12 (`main`: `10M` ; `HEAD`: `125M`) | `nosniff`, `CSP`, suppression `immutable 30d` sur médias révocables, bloc `internal;` | Hors Django (Nginx) |
| **MED-04** | `profiles/medias.py`, `profiles/views.py` | `medias.py:17-56` ; `views.py:1208-1245, 1427-1445` (`HEAD`) | Validation binaire/`ffprobe` + retrait EXIF/GPS (`ffmpeg -map_metadata -1`) | Non |
| **MED-05** | `profiles/views.py`, `infrastructure/systemd/gunicorn.service`, `infrastructure/scripts/deploy.sh` | `views.py:93-95,517,563,582` ; `gunicorn.service:10-15` ; `deploy.sh:25-32` | Streaming voûte (sans `.read()` 100 Mo), `--timeout` Gunicorn, dossier `data/micro_ouvert/` | Hors Django (systemd/deploy) |

---

## 3. Dépendances entre correctifs

```mermaid
flowchart TD
    M["main (9238f46)"] --> C1["682e77c (confidentialite-profil)\nPROD-03, PROD-04, PROD-05"]
    C1 --> A1["a346f8d Partie A\nprofil.html + api_micro_cartes/reagir"]
    C1 --> Q1["Patch temporaire PROD-01\ntemplates/questions.html:1482-1525"]
    M --> X1["XSS-01 + CONS-06\nprofil.html:1063 + config/urls.py"]
    M --> X2["XSS-02 / MED-02\n5 endpoints images (profiles/images.py)"]
    M --> X3["XSS-03 / XSS-04 / XSS-05 / DEF-01"]
    M --> N1["Nginx Vague 1\nnosniff + CSP sur /media/ (10M)"]
    X2 -. "Défense en profondeur" .-> N1
    C1 --> P2["PROD-02 minimal sur main\nOU 2aab232 (profiles/medias.py)"]
    C1 --> C2["CONS-02\napi_micro_ouvert_accueil\n(après arbitrage métier)"]

    C1 --> A2["a346f8d Partie B\nRefonte /questions/ + affiches.py"]
    A2 --> UI2["ddd0775 + 6a7df9e\nVisages + vidéo d'abord"]
    P2 --> UI2
    UI2 --> ARCH["CONS-01 / MED-01 / MED-03\nMICRO_OUVERT_ROOT + vue + X-Accel-Redirect"]
    ARCH --> N2["Nginx Vague 3/4\nlocation internal; + Range + 125M + coupure /media/qdj/"]
    ARCH --> M4["CONS-03 + MED-04 + MED-05\nNettoyage disque + ffprobe/GPS + streaming + Gunicorn"]
    ARCH --> C4["CONS-04 + CONS-05\nOpt-in modèle + voûte Nextcloud"]
```

### Liste des 7 couplages techniques réels à ne jamais rompre

1. **Couplage interne `682e77c` (carrousel collaborateur) :**
   - `templates/reglages.html:312` (`section="carrousel"`) ↔ `profiles/views.py:1017-1022` (`elif section == "carrousel":`) ↔ `profiles/middleware.py:40, 63-67` (`"carrousel"` dans `SECTIONS_REGLAGES`).
   - *Risque si dissocié :* si `middleware.py` vérifie `POST["section"]` sans ajouter `"carrousel"` ou sans le handler `views.py`, les collaborateurs ne peuvent plus enregistrer leur carrousel ; à l'inverse, séparer le formulaire sans la vérification POST laisse `PROD-05` ouvert. **`682e77c` doit être intégré comme un tout atomique.**
2. **Couplage interne `682e77c` (`hud(public=True)`) :**
   - `profiles/models.py:100-124` ↔ `profiles/views.py:474` (`profil_public`) ↔ `templates/profil_public.html:659-666`.
3. **Dépendance `a346f8d` (Partie A) → `682e77c` :**
   - `api_micro_reagir` dans `a346f8d` (`profiles/views.py:1285-1301`) repose sur le filtre `consent_profil=True` introduit au même bloc par `682e77c` (`ligne 1251`). Intégrer `682e77c` **avant** la Partie A de `a346f8d`.
4. **Couplage interne `a346f8d` (Partie B) + `ddd0775` + `6a7df9e` :**
   - `profiles/affiches.py` est importé par `questions()` (`a346f8d`), par les visages d'affiches (`ddd0775`) **et** par `repondre_qdj()` (`6a7df9e:1191`). `templates/micro_ouvert/_motif.html` est inclus par `templates/questions.html` et `templates/repondre_qdj.html` (`6a7df9e`). Ces éléments forment le bloc fonctionnel de la refonte UI et ne doivent pas être portés morceau par morceau sur `main`.
5. **Couplage `2aab232` (`micro-ouvert-reparation`) :**
   - `repondre_qdj()` et `api_audio_upload()` dépendent de `profiles/medias.py` (`erreur_video`, `erreur_audio`, `nom_discret`, `vignette_propre`, `en_arriere_plan`), de `config/settings.py:157` (`VOUTE_EN_ARRIERE_PLAN`), et de `templates/repondre_qdj.html` (`video_max_mo`, `audio_max_mo`, `saisie`).
   - En outre, **ne pas monter `almanak-media.conf` à `125M`** tant que `CONS-01 / MED-01` (stockage hors `/media/`), `MED-03` (suppression `immutable 30d`) et `MED-05` (timeout Gunicorn + streaming voûte) ne sont pas prêts : sinon les vidéos de 100 Mo deviennent fonctionnelles tout en restant publiques 30 jours et en saturant Gunicorn.
6. **Couplage `XSS-02 / MED-02` ↔ `MED-03` (Nginx `/media/`) :**
   - La validation Pillow côté Django empêche de nouveaux fichiers `.html`/`.svg` d'entrer dans `/media/`, tandis que `X-Content-Type-Options: nosniff` et `CSP` côté Nginx neutralisent immédiatement tout fichier douteux qui aurait déjà été déposé avant le patch. Les deux vont ensemble en Vague 1.
7. **Couplage `CONS-01 / MED-01 / MED-03` (architecture médias protégés) ↔ infrastructure OVH :**
   - Le passage de `ReponseQDJ.video`/`audio`/`thumbnail` vers `MICRO_OUVERT_ROOT` + vue Django + `X-Accel-Redirect` est couplé simultanément à : (a) la mise à jour de tous les producteurs d'URLs médias (`templates/questions.html`, `templates/profil_public.html`, `templates/repondre_qdj.html`, `profiles/views.py` dans `questions()`, `api_micro_ouvert_accueil()`, `api_audio_upload()`), (b) la création du bloc `location internal;` Nginx avec support `Range`, et (c) la copie préalable des fichiers existants depuis `/opt/almanak/data/media/qdj/`.

---

## 4. Changements indépendants pouvant être intégrés séparément

Les **7 lots indépendants** ci-dessous n'exigent **aucune migration de base de données**, **aucune refonte UI**, et ferment l'intégralité des vulnérabilités XSS critiques/élevées ainsi que `PROD-01` à `PROD-05` encore actifs en production (`main`) :

| # | Lot indépendant | Contenu exact | Dépendance externe | Conflit au futur remaillage ? |
|---|---|---|---|---|
| **I-1** | **Fast-forward `682e77c`** | Merge fast-forward pur de `682e77c` dans `main` (ferme `PROD-03`, `PROD-04`, `PROD-05` + perte réglages). | Aucune | **Aucun** (`682e77c` est déjà ancêtre commun de `micro-ouvert-instagramable`). |
| **I-2** | **Fermeture complète `PROD-01` + API résonances** | Extraction chirurgicale de `a346f8d` Partie A (`templates/profil.html:1090-1140`, `profiles/views.py:1268,1285-1301`, `ResonanceTest`, `PaquetDuProfilTest`) **+** patch temporaire `_ech()` sur `templates/questions.html:1482-1525`. | Après **I-1** | **Trivial** : `profil.html` et `api_micro_*` sont identiques à `a346f8d` (auto-résolus par Git) ; sur `questions.html`, on conserve intégralement la version refaite de la branche. |
| **I-3** | **Hotfix `XSS-01` & `CONS-06`** | `templates/profil.html:1062-1064` (DOM `createElement`/`textContent` au lieu de `rDiv.innerHTML +=`) + `config/urls.py:386-416` (retrait `@csrf_exempt`, ajout `@login_required` sur `api_question_du_jour` — ou décommissionnement si validé). | Aucune | **Nul** (aucun des 6 commits de la branche ne touche ces lignes ni `config/urls.py`). |
| **I-4** | **Hotfix `XSS-02 / MED-02` + retrait `str(e)`** | Nouveau module dédié `profiles/images.py` (validation Pillow `formats=('JPEG','PNG','WEBP')`, anti-bombe `MAX_IMAGE_PIXELS`, `ImageOps.exif_transpose()`, ré-encodage sans EXIF/GPS, nom UUID `.jpg`/`.webp`) appelé par les 4 vues `profiles/views.py:496-590` et `profiles/collaborateurs.py:209-213` ; retrait des `str(e)` JSON (`views.py:517,563`). | Aucune (complété par **I-7**) | **Nul** : créer `profiles/images.py` au lieu d'anticiper `profiles/medias.py` évite un conflit `add/add` avec `2aab232` (fusion possible ultérieurement). |
| **I-5** | **Hotfix `XSS-03`, `XSS-04`, `XSS-05` & `DEF-01`** | `templates/profil.html:1441,1451` (`textContent` + `white-space:pre-line`), `1004` (`json_script`), `1104,1107` (`_ech(carte.photo_url)`), `1299-1301` (`_esc` avec guillemets) ; `templates/admin_bidoo.html:161` (`data-*` + listener) ; `templates/revue_tri.html:76,88` + `territories/views.py` (DOM API + validation `http(s)`) ; `templates/profil_public.html:609,740,889,895` (`data-*` / `|escapejs`). | Aucune (lignes `1104,1107` de `profil.html` après **I-2**) | **Nul** (fichiers et blocs intacts dans `2aab232..6a7df9e`). |
| **I-6** | **Garde-fou `PROD-02` sur `main` + `CONS-02`** | (a) Garde-fou minimal de 6 lignes dans `repondre_qdj()` (liste blanche d'extensions vidéo/audio + taille 10 Mo sur `main`, pour fermer l'upload `.html`/`.svg` tant que `2aab232` n'est pas déployé) ; (b) après arbitrage produit, filtrer `consent_profil=True` dans `api_micro_ouvert_accueil()` (`profiles/views.py:1362-1398`) et remplacer `max-age=300` par `no-cache`. | Arbitrage produit pour `CONS-02` | `CONS-02` : **Nul**. Garde-fou `PROD-02` dans `repondre_qdj` : **conflit localisé trivial** (remplacé par `2aab232`+`6a7df9e` lors du remaillage). |
| **I-7** | **Durcissement Nginx minimal (`MED-03` partiel)** | Ajout de `X-Content-Type-Options "nosniff" always;` et `Content-Security-Policy "default-src 'none'; sandbox" always;` dans `location /media/` (en gardant `client_max_body_size 10M;` tant que les vidéos protégées ne sont pas en place). | Test navigateur sur `<img>`/`<video>` | **Mineur** (hunk adjacent aux lignes 4–6 modifiées par `2aab232` dans `almanak-media.conf`). |

---

## 5. Tests de non-régression nécessaires

### 5.1 Suites existantes à exécuter à chaque jalon

Dans l'environnement isolé local (`venv\Scripts\python.exe manage.py test ... --settings=config.settings_local`) :

| Jalon | Suites existantes obligatoires | Ce qu'elles garantissent |
|---|---|---|
| **Vague 0 (`682e77c`)** | `profiles.tests_confidentialite`, `profiles.tests`, `profiles.tests_collaborateur`, `accounts.tests`, `territories.tests` | Consentement `consent_profil=False`, `VocalTest`, non-perte `engagements`/`liens`/`carrousel`, filtrage `_lien_sur`, retrait `nb_conversations`, cloisonnement collaborateur, dépôts protégés `DepotTest`. |
| **Vague 1 (Hotfixes sécurité `main`)** | Toutes les suites ci-dessus + classes `ResonanceTest` et `PaquetDuProfilTest` extraites de `profiles.tests_micro_ouvert` | Non-régression profil, réglages, collaborateurs, revue, résonances, échappement deck `profil.html`. |
| **Vagues 2–4 (Branche `micro-ouvert-instagramable` & merge final)** | Ensemble complet : `profiles.tests_confidentialite`, `profiles.tests_micro_ouvert`, `profiles.tests_medias`, `profiles.tests`, `profiles.tests_collaborateur`, `accounts.tests`, `territories.tests` | Circulation affiches, visages, mur, mode vidéo par défaut, limites médias, vignettes Pillow, `nom_discret`, copie voûte, et tous les nouveaux tests sécurité. |

### 5.2 Nouveaux tests obligatoires à créer par lot

| Lot | Fichier de test recommandé | Cas de tests obligatoires (comportement vérifié) |
|---|---|---|
| **Vague 1 (`PROD-01` résiduel, `XSS-01`, `CONS-06`)** | `profiles/tests_securite_xss.py` | 1. `test_questions_ancien_deck_echappe_xss` (tant que l'ancien `questions.html` reste sur `main`).<br>2. `test_qdj_widget_sans_innerhtml_brut` (absence de `rDiv.innerHTML +=` non échappé dans `profil.html`).<br>3. `test_api_question_repondre_refuse_sans_csrf` (`APIClient` / `Client(enforce_csrf_checks=True)` → HTTP 403).<br>4. `test_api_question_du_jour_requiert_connexion` (anonyme → 302/403). |
| **Vague 1 (`XSS-02 / MED-02`, `PROD-02`)** | `profiles/tests_securite_uploads.py` | 1. Sur **chacun des 5 endpoints images** (`api_photo_upload`, `api_photo_action_upload`, `api_banniere_upload`, `api_carrousel_photo_upload`, `offre`) : un fichier `.html` et un `.svg` envoyés avec `Content-Type: image/jpeg` sont **rejetés (HTTP 400)** et rien n'est écrit dans `MEDIA_ROOT`.<br>2. Une image JPEG réelle portant des tags EXIF/GPS est acceptée, ré-encodée avec extension `.jpg`/`.webp` forcée et **dépourvue d'EXIF**.<br>3. Une erreur interne ne divulgue jamais `str(e)` dans le JSON.<br>4. Sur `main` avant `2aab232` : `repondre_qdj` refuse un `.html`/`.svg` envoyé dans `video` ou `audio`. |
| **Vague 1 (`XSS-03/04/05`, `DEF-01`, `CONS-02`)** | `profiles/tests_securite_xss.py` & `profiles/tests_confidentialite.py` | 1. `profil.html` : absence de `d.contenu.replace` injecté en `innerHTML` ; `carte.photo_url` échappé ; `MOI` sérialisé sûrement.<br>2. `admin_bidoo.html` : un prénom contenant `');alert(1);//` ne produit aucune rupture JS dans le rendu HTML.<br>3. `revue_tri.html` / `territories` : rejet des URLs `javascript:` et échappement complet des guillemets.<br>4. `api_micro_ouvert_accueil` : une réponse avec `consent_profil=False, consent_accueil=True` est exclue (selon arbitrage) et `Cache-Control` n'expose pas un cache long post-retrait. |
| **Vague 3 (`CONS-01 / MED-01 / MED-03`)** | `profiles/tests_medias_proteges.py` | Calqué sur `DepotTest` (`profiles/tests_collaborateur.py`) :<br>1. Fichiers `video`, `audio`, `thumbnail` stockés sous `MICRO_OUVERT_ROOT`, **absents de `MEDIA_ROOT`**.<br>2. Réponse `consent_profil=False` : HTTP 404 pour visiteur anonyme et pour un autre membre ; HTTP 200 pour l'auteur connecté.<br>3. Réponse `consent_profil=True` puis passage à `False` : la **même URL média** passe immédiatement de HTTP 200 à HTTP 404.<br>4. Présence systématique de `X-Content-Type-Options: nosniff` et absence de `public, immutable` dans `Cache-Control` ; vérification de l'en-tête `X-Accel-Redirect` en mode production (`DEBUG=False`). |
| **Vague 3 (`CONS-03/04/05`, `MED-04/05`)** | `profiles/tests_medias.py` & `profiles/tests_confidentialite.py` | 1. Remplacement de `video` ou `audio` dans `repondre_qdj` : les anciens fichiers (`video`, `thumbnail`, `audio`) sont **supprimés du disque** après commit.<br>2. Suppression d'une réponse / d'un média par l'auteur : fichiers supprimés du disque et 404 immédiat ; un tiers reçoit 403/404.<br>3. `ReponseQDJ.objects.create(...)` sans argument a `consent_profil=False` (si `CONS-04` opt-in validé).<br>4. `_ecrire_alma_contexte` et `_ecrire_qdj_dans_voute` reflètent le statut de consentement.<br>5. `MED-04` : un fichier texte/HTML renommé `.mp4` ou `.m4a` est refusé (400) ; les métadonnées GPS d'un vrai conteneur MP4 de test sont retirées. |

> **Point de vigilance concret sur les tests existants lors de `MED-04` :**
> Dans le dépôt actuel, `profiles/tests_confidentialite.py:85` (`VocalTest`) envoie `SimpleUploadedFile("v.mp3", b"x", ...)` et `profiles/tests_medias.py` envoie également des octets factices (`b"video"`, `b"audio"`). Dès que `MED-04` activera la validation binaire/`ffprobe`, ces fixtures factices devront être remplacées par de vrais mini-fichiers MP4/MP3 valides générés en mémoire ou stockés en fixture de test, faute de quoi les tests existants échoueront légitimement.

---

## 6. Risques de conflit avec les autres modifications de Micro Ouvert (`2aab232`, `03e7676`, `ddd0775`, `6a7df9e`)

L'analyse des diffs réels de `2aab232`, `03e7676`, `ddd0775` et `6a7df9e` permet de cartographier exactement chaque zone de conflit possible si les Vagues 0 et 1 sont intégrées sur `main` puis remaillées dans `micro-ouvert-instagramable` :

| Fichier | Modifié par `2aab232..6a7df9e` ? | Niveau de risque de conflit | Détail exact issu des diffs Git & règle de résolution |
|---|---|---|---|
| `config/urls.py` | Non | **Nul** | Intact sur toute la branche → `XSS-01` / `CONS-06` s'appliquent sans aucun conflit. |
| `profiles/collaborateurs.py` | Non | **Nul** | Intact → `XSS-02 / MED-02` sur `offre()` s'applique sans conflit. |
| `templates/admin_bidoo.html`, `templates/revue_tri.html`, `territories/views.py` | Non | **Nul** | Intacts → `XSS-04` et `XSS-05` sans conflit. |
| `profiles/views.py` lignes `496–590` (uploads images) et `1362–1417` (`api_micro_ouvert_accueil/consent`) | Non | **Nul** | Aucun des 6 commits n'a touché ces deux zones → `XSS-02 / MED-02` et `CONS-02` s'appliquent proprement. |
| `templates/profil.html` | `a346f8d` uniquement (lignes 1090–1140) | **Nul à très faible** | `XSS-01` (l. 1063), `XSS-03` (l. 1441/1451) et `DEF-01` (l. 1004, 1299) sont hors du bloc `a346f8d`. Seules les lignes `1104/1107` (`carte.photo_url`) sont dans `_creerCarteEl()` : si appliquées après extraction de la Partie A de `a346f8d`, le merge 3-voies conserve la version durcie. |
| `templates/profil_public.html` | `682e77c` (l. 659–666) et `a346f8d` (l. 917, 962) | **Nul** | Les points `DEF-01` (l. 609, 740, 889, 895, 1141) sont distants des 2 hunks de `a346f8d`. |
| `profiles/medias.py` | **Créé par `2aab232`** (92 lignes) | **Élevé si mal isolé → Nul si isolé** | Si le hotfix `XSS-02 / MED-02` créait `profiles/medias.py` sur `main`, le merge déclencherait un conflit `add/add` avec `2aab232`. **Parade :** placer le helper Pillow dans un fichier distinct (`profiles/images.py`) en Vague 1 ; zéro conflit au merge. |
| `templates/questions.html` | Réécrit en `a346f8d` (`1907` l.), modifié en `ddd0775` (`+135/-`) | **Garanti mais trivial** | Le patch temporaire `PROD-01` (l. 1482–1525 sur `main`) entrera en conflit avec la réécriture complète de `a346f8d`. **Résolution mécanique :** conserver intégralement la version `micro-ouvert-instagramable` (qui n'a plus de deck `innerHTML`). |
| `profiles/views.py` lignes `1058–1267` (`questions`, `repondre_qdj`, `api_audio_upload`) | **Zone la plus chaude :** `a346f8d` + `2aab232` (fusionnés en `03e7676` juste entre `_sans_orphelin` et `_copier_reponse_dans_voute`) + `ddd0775` + `6a7df9e` | **Élevé** | **Règle d'or :** ne toucher `repondre_qdj()` sur `main` que par un garde-fou minimal de 6 lignes pour `PROD-02` (clairement délimité), et lors du remaillage en Vague 2 conserver la version `2aab232`+`6a7df9e` (qui utilise `profiles/medias.py`, plus complet). Ne pas toucher `questions()` sur `main`. |
| `templates/repondre_qdj.html` | Modifié par `682e77c`, étendu par `2aab232` (`+129`), **réécrit par `6a7df9e` (`-433/+245`)** | **Élevé si touché avant remaillage** | **Règle d'or :** ne pas appliquer `CONS-04` (opt-in UI) sur l'ancien `repondre_qdj.html` en Vague 1 ; l'appliquer en Vague 3 directement sur le nouveau template issu de `6a7df9e`. |
| `infrastructure/nginx/almanak-media.conf` | Modifié par `2aab232` (l. 4–6 : `10M` → `125M`) | **Modéré (contexte adjacent)** | L'ajout de `nosniff` + `CSP` dans `location /media/` (l. 8–12) touche des lignes voisines du hunk `2aab232` (l. 4–6). Résolution simple : conserver `10M` jusqu'en Vague 3, puis réunir `125M` + `nosniff` + `CSP` + `location internal;` en Vague 3/4. |
| `profiles/models.py` | Modifié par `682e77c` uniquement (l. 100–124, 241) | **Faible (code) / Linéaire (migrations)** | Aucun commit après `682e77c` ne modifie `models.py`. Pour éviter toute branche de migration concurrente dans `profiles/migrations/`, **aucune migration** ne doit être ajoutée en Vagues 0–1 : toutes les migrations (`CONS-04`, `CONS-01/MED-01`) sont créées séquentiellement en Vague 3. |

---

## 7. Ordre d'intégration recommandé

La stratégie en **5 vagues** ci-dessous répond à deux exigences simultanées : (1) fermer au plus vite les failles critiques déjà actives en production (`PROD-01..05` + `XSS-01..03` + `MED-02`) **sans** déployer prématurément l'upload vidéo 100 Mo tant que le stockage protégé n'est pas en place, et (2) minimiser les conflits Git lors du remaillage de `micro-ouvert-instagramable`.

### Vague 0 — Intégration immédiate de `682e77c` sur `main`
- **Action Git prévue (après autorisation) :** fast-forward de `main` (`9238f46`) vers `682e77c` (aucun rebase, aucun nouveau SHA).
- **Risques fermés en production :** `PROD-03` (liens `javascript:`), `PROD-04` (fuites `consent_profil=False` et `api_audio_upload`), `PROD-05` (contournement POST collaborateur), perte de réglages `engagements`/`liens`, fuite `nb_conversations`.
- **Migrations :** 0. **Conflits :** 0.
- **Critère de validation :** 100 % des suites `tests_confidentialite`, `tests`, `tests_collaborateur`, `accounts.tests`, `territories.tests` au vert.

### Vague 1 — Lot sécurité urgent sur `main` (zéro migration, déployable de suite sur OVH)
- **Contenu (lots indépendants I-2 à I-7) :**
  1. Partie A de `a346f8d` (`templates/profil.html:1090-1140`, `api_micro_cartes`, `api_micro_reagir`, `ResonanceTest`, `PaquetDuProfilTest`) + patch temporaire `_ech()` sur `templates/questions.html:1482-1525` → ferme **`PROD-01`**.
  2. Garde-fou minimal dans `repondre_qdj()` (liste blanche d'extensions vidéo/audio + limite 10 Mo cohérente avec Nginx actuel) → ferme **`PROD-02`**.
  3. **`XSS-01` & `CONS-06`** (`profil.html:1062-1064`, `config/urls.py:386-416`).
  4. **`XSS-02 / MED-02`** via module dédié `profiles/images.py` sur les 5 endpoints images + suppression des fuites `str(e)`.
  5. **`XSS-03`, `XSS-04`, `XSS-05` et `DEF-01`**.
  6. **`CONS-02`** sur `api_micro_ouvert_accueil()` (si arbitrage produit validé dès cette étape).
  7. **Nginx Vague 1** : ajout de `X-Content-Type-Options: nosniff` et `CSP` dans `almanak-media.conf` (en maintenant `client_max_body_size 10M;`) + report manuel vérifié sur OVH.
- **Migrations :** 0. **Impact UX :** nul (aucune refonte visuelle).
- **Critère de validation :** nouvelles suites `tests_securite_xss.py` et `tests_securite_uploads.py` au vert + test navigateur de `location /media/` avec `nosniff`/`CSP`.

### Vague 2 — Remaillage sécurité de `main` vers `micro-ouvert-instagramable`
- **Action Git prévue :** fusion (`merge`) de `main` (Vagues 0 + 1) dans `micro-ouvert-instagramable`.
- **Résolutions attendues et bornées :**
  - `templates/questions.html` : garder la version `micro-ouvert-instagramable` (qui a supprimé l'ancien deck).
  - `profiles/views.py` (`repondre_qdj`) : garder la version `2aab232`+`6a7df9e` (`profiles/medias.py`).
  - `infrastructure/nginx/almanak-media.conf` : conserver `nosniff` + `CSP` tout en préparant la transition vers `location internal;` et `125M` (Vague 3).
  - Optionnellement, mutualiser `profiles/images.py` et `vignette_propre()` de `profiles/medias.py`.
- **Critère de validation :** 100 % des suites (existantes + `tests_micro_ouvert` + `tests_medias` + `tests_securite_*`) au vert.

### Vague 3 — Chantier architecture médias protégés & consentement complet (sur `micro-ouvert-instagramable`)
*Prérequis : arbitrages produit/architecture validés (Section 10 du rapport Phase 2.1 : subordination `consent_accueil` → `consent_profil`, opt-in `default=False`, visibilité anonyme vs connectée des médias consentis, disponibilité `ffmpeg`/`ffprobe` sur OVH).*
- **Contenu :**
  1. **`CONS-01 / MED-01 / MED-03` :** stockage dédié `MICRO_OUVERT_ROOT` (`/opt/almanak/data/micro_ouvert/`), vue autorisée `/micro-ouvert/media/<int:rep_id>/<str:kind>/` avec `X-Accel-Redirect` (prod) et `FileResponse` (local), `Cache-Control` compatible révocation, mise à jour de toutes les URLs médias + commande de migration idempotente des fichiers existants.
  2. **`CONS-03` :** suppression `transaction.on_commit(...)` des anciens fichiers (`video`, `thumbnail`, `audio`) dans `repondre_qdj()` + action de suppression par l'auteur.
  3. **`CONS-04` & `CONS-05` :** `consent_profil` `default=False` (migration dédiée) + ajustement `templates/repondre_qdj.html` (version `6a7df9e`) ; marquage/filtrage du consentement dans `_ecrire_qdj_dans_voute`, `_ecrire_alma_contexte` et resynchronisation dans `api_micro_ouvert_consent`.
  4. **`MED-04` & `MED-05` :** validation binaire/`ffprobe` + retrait EXIF/GPS (`ffmpeg -map_metadata -1 -c copy`), mise à jour des fixtures de `tests_medias.py` et `tests_confidentialite.py`, streaming vers Nextcloud (`with rep.video.open('rb') as f:`), ajustement `--timeout` dans `gunicorn.service` et mise à jour de `deploy.sh` (`data/micro_ouvert/`).
- **Critère de validation :** toutes les suites (y compris `tests_medias_proteges.py`) au vert + test de réversibilité des migrations en local (`migrate` avant/arrière) + test de lecture vidéo `Range` (Safari/Chrome/Firefox).

### Vague 4 — Fusion finale dans `main` et mise en production coordonnée
- **Action :** merge de `micro-ouvert-instagramable` dans `main`, préparation Nginx/systemd/copie des médias sur OVH (Section 9), déploiement via `deploy.sh`, puis coupure de `/media/qdj/` dans Nginx et vérifications post-déploiement (y compris lecture vidéo mobile, retrait de consentement en temps réel → HTTP 404, et vérification `X-Content-Type-Options: nosniff`).

---

## 8. Stratégie de sauvegarde et de retour arrière

L'inspection de `infrastructure/scripts/deploy.sh` (lignes 1–52) et `infrastructure/systemd/gunicorn.service` (lignes 1–20) montre un socle favorable aux retours arrière rapides (releases horodatées sous `/opt/almanak/releases/YYYYMMDD_HHMMSS` pointées par le lien symbolique `/opt/almanak/current`), mais avec **trois pièges opérationnels** à encadrer strictement :
1. `deploy.sh` exécute `manage.py migrate` **avant** de basculer `/opt/almanak/current` et **ne crée pas de sauvegarde PostgreSQL**.
2. `deploy.sh` fait `git clone --depth 1` de la branche `main` : un simple rollback de symlink sur le serveur sera écrasé au déploiement suivant si `main` n'est pas aussi remis au propre par `git revert`.
3. `deploy.sh` ne versionne ni ne restaure `/etc/nginx/sites-available/almanak` ni `/etc/systemd/system/gunicorn.service`.

### 8.1 Sauvegardes obligatoires avant chaque déploiement

| Élément | Vagues 0 & 1 | Vagues 3 & 4 | Commande / Mécanisme cible (hors exécution ici) |
|---|---|---|---|
| **État Git** | Obligatoire | Obligatoire | Tag annoté avant fusion/déploiement (ex. `pre-sec-vague1-YYYYMMDD`, `pre-micro-ouvert-vague4-YYYYMMDD`) + note du chemin exact de `readlink -f /opt/almanak/current`. |
| **Base PostgreSQL** | Recommandé (bon réflexe) | **Bloquant obligatoire** | `pg_dump -Fc` de `almanak_production` dans `/opt/almanak/backups/db_YYYYMMDD_HHMMSS.dump` (permissions `600`, taille et intégrité `pg_restore --list` vérifiées). |
| **Configuration Nginx & systemd** | Obligatoire (Vague 1) | **Bloquant obligatoire** | Copie horodatée de `/etc/nginx/sites-available/almanak` et `/etc/systemd/system/gunicorn.service` dans `/opt/almanak/backups/`. |
| **Médias existants (`qdj/`)** | Non modifié | **Bloquant obligatoire** | Archive ou copie complète (`cp -a` / `rsync -a`) de `/opt/almanak/data/media/qdj/` **avant** toute copie vers `/opt/almanak/data/micro_ouvert/` et **sans supprimer** les originaux tant que la période d'observation (7 jours) n'est pas écoulée. |

### 8.2 Procédure de retour arrière par type de vague

#### Cas A — Retour arrière Vague 0 ou Vague 1 (0 migration, 0 déplacement média) — RTO < 1 minute
1. Rebasculer le lien symbolique applicatif vers la release précédente intacte :
   - `ln -sfn /opt/almanak/releases/<RELEASE_PRECEDENTE> /opt/almanak/current`
   - `systemctl restart gunicorn`
2. Si un en-tête Nginx de la Vague 1 causait un blocage imprévu : restaurer la copie de `/etc/nginx/sites-available/almanak`, valider par `nginx -t`, puis `systemctl reload nginx`.
3. Pour stabiliser le dépôt Git avant tout nouveau `deploy.sh`, créer un commit `git revert` sur `main` (jamais de `push --force`).

#### Cas B — Retour arrière Vague 3 / Vague 4 (avec migrations et stockage `MICRO_OUVERT_ROOT`)
- **Principe fondamental : copie puis bascule (jamais `mv` destructif).**
  1. Avant le déploiement, les fichiers existants de `/opt/almanak/data/media/qdj/` sont **copiés** (pas déplacés) vers `/opt/almanak/data/micro_ouvert/` ; l'accès public à `/media/qdj/` est coupé uniquement par règle Nginx (`location ^~ /media/qdj/ { return 404; }`).
  2. Ainsi, en cas d'incident critique dans les heures suivant la mise en prod, les anciens fichiers sont **toujours intacts à leur emplacement d'origine** pour la release précédente.
  3. Toutes les migrations créées en Vague 3 doivent être **strictement réversibles** (pas de suppression destructive de colonne lors de la même vague) et testées dans les deux sens (`migrate` puis `migrate profiles <precedente>`) sur un jeu de données local avant déploiement.
- **Séquence ordonnée de retour arrière (Cas B) :**
  1. Restaurer `/etc/nginx/sites-available/almanak` (et `gunicorn.service` si modifié) → `nginx -t && systemctl reload nginx`.
  2. Revenir aux migrations Django précédentes via l'environnement de la release courante (`manage.py migrate profiles <migration_pre_vague4>`) — ou restaurer le dump `pg_dump` uniquement si des données auraient été corrompues.
  3. Rebasculer `/opt/almanak/current` vers `<RELEASE_PRECEDENTE>` et exécuter `systemctl restart gunicorn`.
  4. Vérifier que les réponses existantes (textes, vidéos, vocaux, vignettes) s'affichent à nouveau, puis préparer un `git revert` propre sur `main`.
  5. *Note sur les médias créés pendant l'incident :* les éventuelles vidéos/vocaux déposés dans `/opt/almanak/data/micro_ouvert/` entre la mise en prod et le rollback restent préservés sur disque (aucune perte de données membres) et pourront être réintégrés lors de la nouvelle tentative.

---

## 9. Interventions Nginx et médias nécessitant une préparation distincte

L'audit des fichiers d'infrastructure confirme que `infrastructure/scripts/deploy.sh` **n'automatise pas** la configuration Nginx ni `gunicorn.service`, et que `infrastructure/nginx/almanak-media.conf` porte explicitement la mention *« deploy.sh n'installe pas ce fichier : à reporter à la main, puis nginx -t et reload »* (ligne 5).

Six chantiers d'infrastructure doivent donc être préparés, validés hors trafic (ou en préproduction) et documentés dans un runbook dédié **séparément** des PR applicatives :

### 9.1 Inventaire préalable sur le serveur OVH (prérequis avant toute rédaction finale)
Avant de finaliser la Vague 1 et surtout la Vague 3, vérifier en lecture seule sur le serveur de production (hors périmètre de la présente session) :
1. Le contenu réel actif de `/etc/nginx/sites-available/almanak` et `/etc/nginx/nginx.conf` (en-têtes globaux existants, `client_max_body_size` effectif, `proxy_read_timeout`, utilisateur système Nginx — `www-data` ou `nginx`).
2. Le nombre et la taille totale des fichiers actuellement présents dans `/opt/almanak/data/media/qdj/{videos,audios,thumbnails}` et l'espace disque disponible dans `/opt/almanak/data/`.
3. La présence, le chemin et la version de `ffmpeg` et `ffprobe` sur OVH (et la compatibilité CPU/mémoire avec `-map_metadata -1 -c copy`).
4. L'état réel des permissions de `/opt/almanak/data/depots/` (déjà en `almanak:almanak`, mode `750` dans `deploy.sh:29-31`) comme référence pour `data/micro_ouvert/`.

### 9.2 Préparation Nginx Vague 1 — En-têtes de sécurité sur `/media/` (sans monter à 125 Mo)
- Ajouter dans `location /media/` :
  ```nginx
  add_header X-Content-Type-Options "nosniff" always;
  add_header Content-Security-Policy "default-src 'none'; sandbox" always;
  ```
- **Pièges Nginx à vérifier impérativement avant mise en prod :**
  1. En Nginx, tout `add_header` dans un bloc `location` **remplace** les `add_header` hérités du bloc `server` (ex. `Strict-Transport-Security`, `Referrer-Policy`). Il faudra vérifier lesquels doivent être reconduits dans `location /media/` (ou regroupés via un snippet inclus).
  2. Vérifier sur navigateur réel (Chrome, Firefox, Safari) que `Content-Security-Policy: default-src 'none'; sandbox` sur les réponses `/media/*` n'altère pas le rendu des `<img src="/media/...">`, `background-image: url('/media/...')` et `<video>` intégrés dans les pages, tout en neutralisant bien l'exécution si un utilisateur ouvre directement un fichier en pleine page.
- **Maintenir `client_max_body_size 10M;`** en Vague 1 : ne pas reporter le `125M` de `2aab232` avant la Vague 4.

### 9.3 Préparation Nginx Vague 3/4 — `X-Accel-Redirect`, permissions UNIX et support `Range`
- Créer le dossier persistant protégé hors `/media/` : `/opt/almanak/data/micro_ouvert/` (à ajouter aussi dans `deploy.sh` à côté de `data/depots/`, lignes 28–31).
- **Permissions UNIX :** Gunicorn tourne sous `User=almanak` (`gunicorn.service:6`) alors que Nginx sert `X-Accel-Redirect` sous son utilisateur worker (`www-data`). Le répertoire `/opt/almanak/data/micro_ouvert/` devra appartenir à `almanak:www-data` avec droits `2750` (setgid groupe) et fichiers en `640` (`FILE_UPLOAD_PERMISSIONS = 0o640`), afin que Nginx puisse lire le fichier sur ordre de Django sans qu'aucun autre compte local ne puisse y accéder.
- **Bloc Nginx `internal;` cible à tester :**
  ```nginx
  location /_interne_micro_ouvert/ {
      internal;
      alias /opt/almanak/data/micro_ouvert/;
      # Ne PAS forcer Cache-Control public/immutable ici : la vue Django pilote Cache-Control
      add_header X-Content-Type-Options "nosniff" always;
      add_header Content-Security-Policy "default-src 'none'; sandbox" always;
  }
  ```
- **Validation critique obligatoire (Safari / iOS) :** vérifier que Nginx répond bien en **`HTTP 206 Partial Content`** avec `Accept-Ranges: bytes` sur une requête `Range: bytes=0-1` transitant par `X-Accel-Redirect` (Safari refuse de lire les vidéos MP4/MOV sans support `Range`), et que `Cache-Control` émis par Django (`private, no-store` pour un média privé ; `private, no-cache, must-revalidate` ou `max-age=0, must-revalidate` pour un média public révocable) est bien conservé dans la réponse finale.

### 9.4 Préparation de la coupure `/media/qdj/` et migration des médias existants
- Écrire et tester sur jeu d'essai local une commande Django idempotente (ex. `migrer_medias_micro_ouvert`) qui :
  1. Copie les fichiers référencés par `ReponseQDJ` (`video`, `audio`, `thumbnail`) de `/opt/almanak/data/media/qdj/` vers `/opt/almanak/data/micro_ouvert/` en vérifiant taille et somme de contrôle.
  2. Met à jour les chemins relatifs en base si le schéma de chemin change (en transaction atomique).
  3. Signale tout fichier orphelin présent dans `media/qdj/` non référencé en base (hérité de `CONS-03`).
- Immédiatement après bascule Vague 4 validée, ajouter dans Nginx :
  ```nginx
  location ^~ /media/qdj/ {
      return 404;
  }
  ```
  pour garantir qu'aucune ancienne URL publique `/media/qdj/...` ne puisse continuer à être servie, même avant la purge différée (J+7) des fichiers d'archive.

### 9.5 Synchronisation de la limite `125M` et des timeouts Nginx / Gunicorn (`MED-05`)
L'activation des vidéos jusqu'à 100 Mo (`profiles/medias.py`: `VIDEO_MAX_MO = 100`, `AUDIO_MAX_MO = 20`, `VIGNETTE_MAX_MO = 2`) impose d'aligner **quatre réglages ensemble** en Vague 4 :
1. **Nginx :** `client_max_body_size 125M;` (idéalement restreint aux emplacements d'upload ou vérifié globalement) + `proxy_read_timeout 180s;` / `proxy_send_timeout 180s;` + `proxy_request_buffering on;` (vérifier l'espace libre dans `/var/lib/nginx/body/` pour absorber des uploads simultanés de 100 Mo).
2. **Gunicorn (`infrastructure/systemd/gunicorn.service:10-15`) :** ajouter `--timeout 120` (au lieu de 30 s par défaut) et vérifier le nombre de workers (`--workers 3`) ; prévoir `systemctl daemon-reload && systemctl restart gunicorn` lors du déploiement car `deploy.sh` ne recharge pas les unités systemd.
3. **Django (`profiles/views.py:93-95`) :** remplacer `rep.video.read()` par un envoi en flux (`with rep.video.open('rb') as f:`) dans `_ecrire_qdj_dans_voute`, afin qu'un upload de 100 Mo ne provoque pas un pic RAM de 100 Mo par thread en arrière-plan.
4. **Coût de `deploy.sh` :** ajouter un contrôle (non destructif ou alerte claire) rappelant la synchronisation de `almanak-media.conf` et `gunicorn.service` pour éviter toute dérive silencieuse entre Git et OVH.

### 9.6 Préparation du pipeline FFmpeg / FFprobe (`MED-04`)
- Vérifier avant la Vague 3 si `ffmpeg` / `ffprobe` sont installés sur OVH et tester en conditions réelles :
  1. Le temps d'exécution de `ffprobe` (validation des flux vidéo/audio et durée maximale) sur une vidéo mobile de 100 Mo (objectif < 1 s).
  2. Le temps d'exécution et le comportement de `ffmpeg -i <entree> -map_metadata -1 -c copy -movflags +faststart <sortie>` sur des fichiers `.mp4`, `.mov` (iPhone) et `.webm` (Android/Chrome), y compris la vérification qu'aucune coordonnée GPS (`location`, `com.apple.quicktime.location.ISO6709`) ne subsiste après copie sans ré-encodage.
  3. Prévoir un timeout explicite sur les sous-processus `subprocess.run(..., timeout=...)`, l'exécution sans shell (`shell=False`), et le nettoyage garanti des fichiers temporaires (`tempfile`) en cas d'échec ou de fichier corrompu.

---

## Synthèse décisionnelle avant autorisation d'exécution

Ce plan permet de sécuriser immédiatement la production existante **sans bloquer ni casser** le chantier `micro-ouvert-instagramable` :

1. **Vague 0 (`682e77c`) + Vague 1 (hotfixes XSS/uploads/Nginx `nosniff`)** : 0 migration, conflits quasi nuls, ferment **100 % des failles XSS critiques et élevées (`XSS-01..05`, `MED-02`, `PROD-01..05`)** déjà actives en production.
2. **Vague 2 (remaillage `main` → `micro-ouvert-instagramable`)** : fusion propre et prévisible sur 3 fichiers identifiés.
3. **Vague 3 (architecture médias protégés + consentement strict + FFprobe/GPS) + Vague 4 (déploiement coordonné Nginx/OVH)** : résolvent les risques aggravés par la refonte vidéo (`CONS-01..05`, `MED-01`, `MED-03..05`) avant la mise en production de Micro Ouvert.

**En attente d'autorisation explicite** sur :
- l'ordre des vagues (en particulier le démarrage par Vague 0 + Vague 1), et
- les arbitrages produit/architecture ouverts (`CONS-02`, `CONS-04`, visibilité anonyme vs membres des médias consentis, sort de l'ancien widget `/api/question-du-jour/`).
