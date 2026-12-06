# MICRO OUVERT — RAPPORT WAVE 3.3
## Durcissement final du pipeline vidéo/audio (`MED-04`, `MED-05`, `CONS-05`, point sur `CONS-04`)

- **Date :** 2026-12-03
- **Branche de travail :** `micro-ouvert-instagramable` (base `05dac8d`)
- **Référence production :** `main` (`9238f46`) — strictement intacte
- **Environnement de validation :** développement local Windows, Django (`config.settings_local`), SQLite en mémoire, `ffmpeg 9.1` / `ffprobe 9.1`

---

## 1. Matrice des risques (`CONS-04`, `CONS-05`, `MED-04`, `MED-05`) — Traités et non traités

| ID | Risque initial (Audits Phase 2) | État avant Wave 3.3 (après Waves 2, 3.1, 3.2) | Action Wave 3.3 | Statut final | Test de vérification |
|---|---|---|---|---|---|
| **MED-04** | Validation vidéo/audio uniquement par extension + conservation des métadonnées GPS/EXIF/appareil dans les fichiers diffusés | Extensions et tailles vérifiées (`medias.py`), stockage privé (`MICRO_OUVERT_ROOT`), cycle de vie transactionnel (`CONS-03`), mais aucun contrôle binaire/`ffprobe`, aucune détection de fichier tronqué, et GPS/tags conservés | Validation multi-couches réelle : octets magiques, intégrité structurelle (ISO BMFF/WAV/MP3), sonde `ffprobe`, remux sans ré-encodage `ffmpeg -c copy` avec purge complète des métadonnées (`-map_metadata -1`, `-map_metadata:s -1`, `-map_chapters -1`, `-dn -sn`, `-movflags +faststart`), sonde post-remux, durcissement `vignette_propre()` | **Traité** | `profiles/tests_pipeline_medias.py` (`test_01` à `test_07`) |
| **MED-05** | `rep.video.read()` charge jusqu'à 100 Mo en RAM vers la voûte ; Gunicorn sans `--timeout` (défaut 30 s) ; dérive Nginx/OVH ; fuites d'erreur `str(e)` | Fuites d'erreur `str(e)` et `ContentFile(fichier.read())` images déjà corrigés en Phase 2.4 ; lecture HTTP Range / `HEAD` / `206` / `416` implémentée en Wave 3.1 ; restaient `rep.video.read()` dans `_ecrire_qdj_dans_voute`, retry flux dans `VouteAdapter._put`, et `--timeout` Gunicorn | Envoi streaming `with rep.video.open('rb') as flux:` sans `.read()`, `seek(0)` sur retry HTTP 404/409 dans `VouteAdapter._put`, streaming temporaire sur disque (`FichierMediaPrepare`) lors des uploads vidéo/audio, `--timeout 120` justifié dans `gunicorn.service`, prérequis Nginx documentés dans `almanak-media.conf` | **Traité** (côté code & conf versionnée ; application OVH à faire en déploiement) | `profiles/tests_pipeline_medias.py` (`test_08`, `test_09`) |
| **CONS-05** | Copie vers la voûte Nextcloud sans marqueurs de consentement, `alma-contexte.md` sans distinction privé/public, et `api_micro_ouvert_consent` sans resynchronisation voûte | Non traité en Waves 2–3.2 | Ajout des marqueurs factuels `consent_profil` / `consent_accueil` dans le frontmatter Markdown de `_ecrire_qdj_dans_voute`, annotation `*(privé)*` dans `_ecrire_alma_contexte`, et synchronisation métadonnées en arrière-plan depuis `api_micro_ouvert_consent` (sans ré-upload vidéo ni suppression dans la voûte) | **Traité partiellement (sans changement de politique)** — reste un arbitrage produit ouvert : conserver les réponses privées annotées dans la voûte personnelle d'Alma ou les en exclure complètement | `profiles/tests_pipeline_medias.py` (`test_10`) |
| **CONS-04** | `ReponseQDJ.consent_profil` à `default=True` dans `profiles/models.py` et case pré-cochée en première réponse dans `templates/repondre_qdj.html` | Non traité (arbitrage produit ouvert depuis Phase 2.1 / 2.3) | **Volontairement non modifié** : changer la valeur par défaut ou le pré-cochage constitue un changement de politique de consentement + migration de schéma, interdit sans décision explicite du propriétaire du produit | **Non traité (bloqué par arbitrage produit requis)** | N/A — documenté pour arbitrage produit avant Wave 4 |

### Autres points volontairement hors périmètre (conformément aux garde-fous)
- **CONS-02** (subordination éventuelle de `consent_accueil` à `consent_profil`) : arbitrage produit ouvert, inchangé.
- **`profiles/collaborateurs.py:248` (`MAX_DEPOT = 9 Mo`)** : concerne les dépôts collaborateurs, hors périmètre Micro Ouvert (aucune refonte générale).
- **MP3 CBR sans en-tête Xing/Info tronqué exactement sur une frontière de trame MPEG** : un flux MP3 brut sans en-tête VBR/Xing coupé proprement entre deux trames reste un flux MPEG syntaxiquement valide plus court ; la troncature est en revanche strictement détectée pour MP4/M4V/MOV/M4A (boîtes ISO BMFF + `ffmpeg`), WebM (`ffmpeg` `File ended prematurely`), OGG (`ffprobe`/`ffmpeg`), WAV (taille `RIFF` + `ffmpeg`) et MP3 doté d'en-tête ID3v2 / Xing-Info (couvrant les encodeurs standards dont LAME).

---

## 2. Fichiers créés et modifiés (Wave 3.3)

### Fichiers créés
- `profiles/tests_pipeline_medias.py` — 10 tests complets couvrant les 10 catégories obligatoires Wave 3.3 (`TransactionTestCase`).
- `profiles/fixtures_medias_test.py` — générateur mis en cache (`lru_cache`) de vrais mini-fichiers vidéo/audio (`mp4`, `mov`, `webm`, `m4a`, `mp3`, `ogg`, `wav`, `webm` live façon `MediaRecorder`, fichiers avec métadonnées GPS et rotation `Display Matrix`).
- `docs/audits/RAPPORT_WAVE_3_3.md` — présent rapport.

### Fichiers modifiés (code applicatif et infrastructure versionnée)
- `profiles/medias.py` — validation réelle multi-couches (`preparer_video`, `preparer_audio`, `outils_ffmpeg`, `FichierMediaPrepare`), vérification octets magiques et intégrité structurelle, contrôle `ffprobe`, remux sans ré-encodage `ffmpeg -c copy` avec suppression GPS/métadonnées, vérification post-remux, et ré-encodage vierge dans `vignette_propre()`.
- `config/nextcloud.py` — prise en charge des flux binaires streamés dans `VouteAdapter.deposer()` et rembobinage `seek(0)` avant réessai HTTP 404/409 dans `VouteAdapter._put()`, avec timeout borné `(10, 120)`.
- `profiles/views.py` — branchement de `preparer_video()` / `preparer_audio()` avec nettoyage `finally` garanti dans `repondre_qdj` et `api_audio_upload` ; passage de `_ecrire_qdj_dans_voute` en lecture streaming (`with rep.video.open('rb') as flux:`) sans `rep.video.read()` ; marqueurs `consent_profil`/`consent_accueil` (`CONS-05`), annotation `*(privé)*` dans `_ecrire_alma_contexte`, et synchronisation métadonnées dans `api_micro_ouvert_consent`.
- `infrastructure/systemd/gunicorn.service` — ajout de `--timeout 120` (justifié : uploads vidéo jusqu'à 100 Mo sur réseau mobile + `ffprobe`/`ffmpeg -c copy`).
- `infrastructure/nginx/almanak-media.conf` — documentation explicite des prérequis OVH (`apt install ffmpeg`, `proxy_read_timeout 180s`, `proxy_send_timeout 180s`, espace `/var/lib/nginx/body/`).

### Suites de tests existantes adaptées aux vrais formats médias
Comme anticipé dans `docs/audits/PLAN_INTEGRATION_CORRECTIFS_SECURITE.md` (Section 5), les 4 suites qui envoyaient des octets factices (`b"video"`, `b"audio"`, `b"x"`) vers `/questions/repondre/` et `/api/micro-ouvert/audio/` ont été mises à jour pour envoyer de vrais mini-fichiers MP4/M4A/MP3 valides via `profiles/fixtures_medias_test.py` :
- `profiles/tests_medias.py`
- `profiles/tests_confidentialite.py`
- `profiles/tests_medias_prives.py`
- `profiles/tests_cycle_vie_medias.py` (également adapté pour recevoir un flux binaire streamé dans `FauxVouteAdapter.deposer`)

---

## 3. Comportements avant / après

| Domaine | Avant Wave 3.3 | Après Wave 3.3 |
|---|---|---|
| **Validation vidéo / audio** | Extension + `size > 0` + `size <= max` uniquement (`b"<script>"` renommé `.mp4` ou fichier tronqué accepté). | 4 barrières successives : (1) extension + taille + octets magiques, (2) intégrité de conteneur (boîtes ISO BMFF, taille RIFF WAV, en-tête ID3/Xing MP3), (3) sonde `ffprobe` (`shell=False`, timeout 15 s, format compatible, flux vidéo non-pochette/non-image ou flux audio réel, dimensions `<= 4096×4096` / `16 Mpx`, durée `<= 10 min` vidéo / `15 min` audio), (4) remux `ffmpeg -xerror` + contrôle `stderr` vide + sonde post-remux. |
| **Vocaux navigateur (`MediaRecorder` WebM)** | Acceptés sans vérification de durée ni de seekabilité. | Remuxés sans ré-encodage (`-c copy`) ce qui écrit la durée réelle et rend le flux WebM navigable, puis contrôlés en durée par `ffprobe`. |
| **Métadonnées GPS & vie privée** | Coordonnées GPS (`location`, `com.apple.quicktime.location.ISO6709`), modèle de téléphone, titre/commentaire conservés tels quels dans les fichiers servis. | Remux sans ré-encodage `ffmpeg -map_metadata -1 -map_metadata:s -1 -map_chapters -1 -dn -sn -fflags +bitexact -c copy` (+ `-movflags +faststart` sur MP4/M4V/MOV/M4A). Qualité et matrice de rotation mobile (`Display Matrix`) préservées ; GPS et tags personnels absents tant en `ffprobe` qu'en octets bruts. Vignettes JPEG reconstruites depuis les pixels bruts (zéro EXIF/GPS). |
| **Absence de `ffmpeg`/`ffprobe`** | Non vérifié. | **Échec fermé** : le serveur refuse l'upload proprement et journalise une erreur critique, sans jamais prétendre qu'un média a été validé ou nettoyé. |
| **Empreinte mémoire lors de l'upload et copie voûte** | `rep.video.read()` chargeait jusqu'à 100 Mo en RAM par thread dans `_ecrire_qdj_dans_voute`. | Copie par blocs de 64 Ko vers fichier temporaire nettoyé dans `finally` (`FichierMediaPrepare`), puis transfert streaming vers Nextcloud (`with rep.video.open('rb') as flux:`) avec `seek(0)` sécurisé avant retry 404/409. |
| **Timeout Gunicorn** | 30 s par défaut dans `gunicorn.service` (risque HTTP 502 sur vidéo mobile 100 Mo). | `--timeout 120` explicitement justifié dans `infrastructure/systemd/gunicorn.service`. |
| **Voûte Nextcloud (`CONS-05`)** | Frontmatter sans `consent_profil`/`consent_accueil`, pas de marqueur privé dans `alma-contexte.md`, pas de sync sur `api_micro_ouvert_consent`. | Marqueurs `consent_profil`/`consent_accueil` écrits dans la note QDJ, réponses privées annotées `*(privé)*` dans `alma-contexte.md`, synchronisation légère sur `api_micro_ouvert_consent` sans ré-upload vidéo ni suppression dans la voûte. |

---

## 4. Tests ajoutés (`profiles/tests_pipeline_medias.py`)

1. `test_01_videos_valides_acceptees_mp4_mov_webm` — acceptation de vrais `.mp4` (avec rotation `Display Matrix` 90° préservée), `.mov` et `.webm`.
2. `test_02_audios_valides_acceptes_dont_webm_mediarecorder` — acceptation de vrais `.m4a`, `.mp3`, `.ogg`, `.wav` et `.webm` live sans `Duration` d'en-tête (façon `MediaRecorder`).
3. `test_03_fichiers_falsifies_ou_malformes_refuses` — refus HTML/JS, SVG, texte, JPEG renommé `.mp4`, WAV renommé `.mp4`/`.mp3`, audio-seul en vidéo, vidéo muette en audio, en-têtes `ftyp`/EBML corrompus ; 0 ligne DB et 0 fichier privé créé.
4. `test_04_fichiers_tronques_refuses` — refus des fichiers tronqués : MP4 faststart (60 %), MOV (60 %), WebM (60 %), WAV (50 %), OGG (50 %), M4A (50 %), WebM audio (50 %), MP3 Xing (50 %).
5. `test_05_limites_taille_duree_et_resolution_refusees` — refus propre de taille excessive (avec préservation du texte saisi), durée excessive et résolution excessive.
6. `test_06_metadonnees_gps_et_personnelles_absentes_video_audio_vignette` — preuve réelle (`ffprobe` + inspection des octets bruts effectivement servis par `/micro-ouvert/media/...`) de l'absence de coordonnées GPS (`45.5017`, `073.5673`), modèle d'appareil (`iPhone 15 Pro`) et tags personnels dans MP4, MOV, MP3 et vignette JPEG.
7. `test_07_echec_traitement_preserve_ancien_media` — panne `ffmpeg` ou absence de `ffmpeg`/`ffprobe` lors d'un remplacement : l'ancien média en base et sur disque reste 100 % intact.
8. `test_08_streaming_voute_sans_read_integral_et_echec_sans_orphelin` — preuve du passage d'un flux fichier (jamais `bytes`) à `VouteAdapter.deposer()`, preuve du rembobinage `seek(0)` sur retry HTTP 404→201 dans `VouteAdapter._put()`, résilience en cas d'échec réseau Nextcloud et d'échec stockage local sans fichier orphelin.
9. `test_09_lecture_et_requetes_range_sur_medias_nettoyes` — non-régression complète sur médias réellement nettoyés : `GET` 200, `HEAD` 200, `GET` Range `206`, `HEAD` Range `206`, Range hors bornes `416`, en-têtes `Accept-Ranges`, `X-Content-Type-Options: nosniff`, `Vary: Cookie`.
10. `test_10_preservation_voute_nextcloud_et_marqueurs_consentement_cons05` — conservation intégrale des fichiers de la voûte lors d'un remplacement ou d'une suppression locale, absence de GPS dans la copie voûte, présence des marqueurs `consent_profil`/`consent_accueil` et `*(privé)*`, et mise à jour via `api_micro_ouvert_consent` sans ré-upload vidéo.

---

## 5. Résultat exact des vérifications et de la suite complète

| Vérification | Commande | Résultat exact |
|---|---|---|
| Contrôle système Django | `venv\Scripts\python.exe manage.py check --settings=config.settings_local` | `System check identified no issues (0 silenced).` |
| Contrôle migrations | `venv\Scripts\python.exe manage.py makemigrations --check --dry-run --settings=config.settings_local` | `No changes detected` |
| Suite ciblée Wave 3.3 | `venv\Scripts\python.exe manage.py test profiles.tests_pipeline_medias --settings=config.settings_local -v 2` | **10 / 10 OK** (`11,474 s`, 0 échec, 0 erreur, 0 ignoré) |
| **Suite complète unique du projet** | `venv\Scripts\python.exe manage.py test --settings=config.settings_local -v 1` | **325 / 325 OK** (`412,252 s`, 0 échec, 0 erreur, 0 ignoré — `315` existants + `10` nouveaux Wave 3.3) |

---

## 6. Dépendances FFmpeg / ffprobe réellement disponibles en local

Vérifiées directement dans l'environnement local Windows :
- **`ffmpeg`** : `C:\Users\jonat\AppData\Local\Microsoft\WinGet\Links\ffmpeg.exe` — **version `9.1-full_build-www.gyan.dev`** (`libavformat 63.16.100`, `libavcodec 63.24.100`, `libavutil 61.19.100`)
- **`ffprobe`** : `C:\Users\jonat\AppData\Local\Microsoft\WinGet\Links\ffprobe.exe` — **version `9.1-full_build-www.gyan.dev`**
- Détection automatique via `shutil.which` et surcharge possible via `settings.MICRO_OUVERT_FFMPEG_PATH` / `settings.MICRO_OUVERT_FFPROBE_PATH` si le PATH systemd est restreint.

---

## 7. Prérequis restants sur le serveur OVH (non exécutés à ce stade)

Avant tout déploiement futur (Wave 4), les actions suivantes restent à exécuter et valider sur OVH :
1. **Installer FFmpeg / FFprobe** sur le serveur OVH (`sudo apt update && sudo apt install -y ffmpeg`) et vérifier `which ffmpeg ffprobe` depuis l'utilisateur de service `almanak` (le pipeline refuse volontairement les uploads si les binaires sont absents).
2. **Créer et initialiser le stockage privé** `/opt/almanak/data/micro_ouvert/` (`almanak:www-data`, `chmod 2750`), copier les médias existants de `/opt/almanak/data/media/qdj/` vers `/opt/almanak/data/micro_ouvert/qdj/` sans rien supprimer avant validation complète.
3. **Reporter et valider la configuration Nginx** (`infrastructure/nginx/almanak-media.conf`) dans `/etc/nginx/sites-available/almanak` :
   - `client_max_body_size 125M;` ;
   - `proxy_read_timeout 180s;` et `proxy_send_timeout 180s;` sur l'upstream Gunicorn ;
   - vérifier l'espace disque disponible dans `/var/lib/nginx/body/` ;
   - bloc `location /_interne_micro_ouvert/ { internal; alias /opt/almanak/data/micro_ouvert/; }` ;
   - reconduire les en-têtes du bloc `server {}` dans `location /media/` ;
   - tester `nginx -t` puis reload, activer `MICRO_OUVERT_ACCEL_PREFIX=/_interne_micro_ouvert/` dans `/etc/almanak/almanak.env`, vérifier la lecture HTTP `Range` (`206`) sur mobile/desktop, puis seulement activer `location ^~ /media/qdj/ { return 404; }`.
4. **Reporter l'unité systemd Gunicorn** (`infrastructure/systemd/gunicorn.service` avec `--timeout 120`) dans `/etc/systemd/system/gunicorn.service`, puis `systemctl daemon-reload && systemctl restart gunicorn`.
5. **Trancher les arbitrages produit ouverts** avant ou indépendamment de la mise en prod : `CONS-04` (`consent_profil` opt-in vs opt-out), `CONS-02` (subordination `consent_accueil` → `consent_profil`), et sort des réponses privées dans `alma-contexte.md` (`CONS-05`).

---

## 8. État Git et intégrité de `main` et de la production

- **Branche active :** `micro-ouvert-instagramable`
- **`HEAD` :** `05dac8d` (inchangé — aucun commit créé)
- **`main` :** `9238f46` (strictement intacte, jamais modifiée)
- **Actions interdites confirmées non exécutées :** aucun commit, aucun push, aucun merge ni rebase, aucun déploiement, aucune connexion ni suppression de média en production, aucune Wave 4 démarrée.

Les fondations techniques sécurité & médias de Micro Ouvert (Waves 1, 3.1, 3.2 et 3.3) sont terminées et vérifiées (`325 / 325` tests au vert). Prêt pour la validation visuelle et fonctionnelle de Micro Ouvert dans le navigateur.
