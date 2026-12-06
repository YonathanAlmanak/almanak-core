# Médias privés Micro Ouvert — Architecture, Matrice de permissions & Migration (Vague 3.1)

**Statut :** Fondation implémentée sur la branche `micro-ouvert-instagramable` (non déployée sur OVH)  
**Date :** 2026-12-03  
**Périmètre :** Stockage hors `/media/`, vue protégée `/micro-ouvert/media/<id>/<kind>/`, support HTTP `Range` & Nginx `X-Accel-Redirect`, sans modification des valeurs par défaut ni de la sémantique actuelle des consentements.

---

## 1. Architecture cible

```mermaid
flowchart LR
    U["Navigateur / Lecteur vidéo-audio"] -->|"GET / HEAD /micro-ouvert/media/42/video/\n(+ Range: bytes=...)"| N["Nginx (almanak.neovillage.org)"]
    N -->|"proxy_pass"| D["Vue Django micro_ouvert_media\n(profiles/medias_prives.py)"]
    D -->|"1. Vérifie pk entier & kind ∈ {video,audio,thumbnail}\n2. Vérifie peut_voir_media(user, rep)\n3. Résout canoniquement sans traversée ni symlink"| FS[("MICRO_OUVERT_ROOT\n/opt/almanak/data/micro_ouvert/\n(hors /media/, chmod 2750)")]
    D -->|"Prod : X-Accel-Redirect:\n/_interne_micro_ouvert/qdj/videos/uuid.mp4\n(+ Cache-Control, Vary, nosniff, CSP)"| N
    N -->|"location internal; (sendfile + HTTP 206 Range)"| FS
    N -->|"Flux 200 / 206 (jamais X-Accel-Redirect)"| U
```

### Composants implémentés

| Composant | Emplacement | Rôle |
|---|---|---|
| **Configuration stockage** | `config/settings.py` | `MICRO_OUVERT_ROOT` (`/opt/almanak/data/micro_ouvert` si `/opt/almanak/data` existe, sinon `BASE_DIR/micro_ouvert` ; isolé dans un dossier temporaire pendant `manage.py test`), `MICRO_OUVERT_ACCEL_PREFIX` (vide en dev/test, `/_interne_micro_ouvert/` sur OVH une fois Nginx prêt), `MICRO_OUVERT_FALLBACK_MEDIA` (`False` par défaut). |
| **Stockage & champs privés** | `profiles/medias_prives.py`, `profiles/models.py` | `StockageMicroOuvert` (hérite de `FileSystemStorage`, `base_url=None`, permissions `0o640`, suit dynamiquement `settings.MICRO_OUVERT_ROOT`) + `ChampMediaPrive` / `ChampImagePrivee` sur `ReponseQDJ.{audio,video,thumbnail}` : `.url` retourne toujours `/micro-ouvert/media/<rep_id>/<kind>/` (jamais `/media/qdj/...` ni le nom physique). |
| **Migration Django** | `profiles/migrations/0027_medias_prives_micro_ouvert.py` | `SeparateDatabaseAndState` à **0 instruction SQL** (`-- (no-op)`) : zéro verrou de table, 100 % réversible (`migrate profiles 0026`), aucune donnée ni aucun fichier touché. |
| **Vue & routage protégés** | `profiles/views.py` (`micro_ouvert_media`), `config/urls.py`, `profiles/middleware.py` | Route `GET`/`HEAD` `/micro-ouvert/media/<int:rep_id>/<str:kind>/` (ouverte aux collaborateurs dans `CHEMINS_PERMIS` sous contrôle strict des mêmes permissions). |
| **Sécurité chemins & en-têtes** | `profiles/medias_prives.py` (`resoudre_chemin_sur`, `_appliquer_entetes_securite`) | Rejette tout `kind` hors `(video, audio, thumbnail)`, octet nul, antislash, chemin absolu, `..`, lecteur Windows, dossier et **tout lien symbolique** (intermédiaire ou final). Émet `X-Content-Type-Options: nosniff`, `Content-Security-Policy`, `Vary: Cookie` et `Cache-Control` adapté (`private, no-store` ou `private, no-cache, must-revalidate` — jamais `public, immutable`). |
| **Diffusion `Range` & `X-Accel-Redirect`** | `profiles/medias_prives.py` (`servir_media_micro_ouvert`) | En production (si `MICRO_OUVERT_ACCEL_PREFIX` défini), délègue à Nginx via `X-Accel-Redirect` (sendfile + HTTP 206 natif). En local/tests, assure le streaming RFC 7233 (`200`, `206 Partial Content`, `HEAD`, `416 Range Not Satisfiable`, `Accept-Ranges: bytes`). |

---

## 2. Matrice des permissions (sémantique actuelle, sans modification de politique)

> **Règle de la Vague 3.1 :** aucune valeur par défaut (`consent_profil=True`, `consent_accueil=False`, `publie=True`) ni aucune règle métier de consentement n'a été modifiée. La fonction centralisée `peut_voir_media(user, rep)` reproduit exactement la visibilité actuelle des vues Almanak et permettra un ajustement en une ligne dès que les arbitrages produit (`CONS-02`, `CONS-04`) seront tranchés.

| Scénario / État du média (`ReponseQDJ`) | Propriétaire connecté | Utilisateur connecté autorisé (pionnier ou collaborateur) | Autre utilisateur connecté (y compris admin non propriétaire) | Visiteur anonyme | `Cache-Control` émis |
|---|---|---|---|---|---|
| **Média privé** (`publie=True`, `consent_profil=False`, `consent_accueil=False`) | **200 / 206** | **404** *(non autorisé)* | **404** | **404** | `private, no-store` |
| **Média non publié / brouillon** (`publie=False`, quels que soient `consent_*`) | **200 / 206** | **404** | **404** | **404** | `private, no-store` |
| **Média public profil** (`publie=True`, `consent_profil=True`, `consent_accueil=False`) | **200 / 206** | **200 / 206** *(profil public & `/questions/` ouverts)* | **200 / 206** | **200 / 206** | `private, no-cache, must-revalidate` |
| **Média accueil public uniquement** (`publie=True`, `consent_profil=False`, `consent_accueil=True`) *(état actuel `CONS-02`)* | **200 / 206** | **200 / 206** *(exposé par `/api/micro-ouvert/accueil/`)* | **200 / 206** | **200 / 206** | `private, no-cache, must-revalidate` |
| **Média profil + accueil** (`publie=True`, `consent_profil=True`, `consent_accueil=True`) | **200 / 206** | **200 / 206** | **200 / 206** | **200 / 206** | `private, no-cache, must-revalidate` |
| **Retrait complet du consentement** (`consent_profil=False` **et** `consent_accueil=False`, ou `publie=False`) | **200 / 206** | **404 immédiat** | **404 immédiat** | **404 immédiat** | `private, no-store` |

### Points d'attention documentés sur la politique actuelle
1. **Choix du code HTTP `404` sur refus :** cohérent avec `fichier_depot` (`profiles/collaborateurs.py:316`) et `api_micro_reagir` (`profiles/views.py:1347`), il empêche de deviner l'existence d'un média privé à partir d'un `rep_id`.
2. **Cas `consent_profil=False, consent_accueil=True` (`CONS-02` en attente d'arbitrage) :** aujourd'hui, `api_micro_ouvert_accueil()` diffuse les médias où `publie=True, consent_accueil=True` et `templates/repondre_qdj.html:153` indique *« Visible sur l'accueil de neovillage.org seulement »*. Si le propriétaire produit décide ultérieurement de subordonner `consent_accueil` à `consent_profil`, il suffira de passer la condition dans `peut_voir_media()` à `bool(rep.publie and rep.consent_profil)`.
3. **Visibilité anonyme des médias consentis :** `/questions/` et `/p/<username>/` étant actuellement publics sans connexion, les médias avec `consent_profil=True` restent lisibles par les visiteurs anonymes (mais révocables instantanément grâce à l'absence de `public, immutable`).

---

## 3. Configuration Nginx requise sur OVH (documentée, non déployée)

Le fichier versionné [infrastructure/nginx/almanak-media.conf](file:///C:/Users/jonat/almanak-core-micro-ouvert/infrastructure/nginx/almanak-media.conf) a été enrichi sans toucher au serveur OVH.

### Bloc interne `X-Accel-Redirect` à reporter dans `/etc/nginx/sites-available/almanak`

```nginx
location /_interne_micro_ouvert/ {
    internal;
    alias /opt/almanak/data/micro_ouvert/;
    # Ne pas définir Cache-Control ni expires ici : la vue Django pilote
    # Cache-Control, Vary, Content-Type, X-Content-Type-Options et CSP.
    # Nginx gère nativement sendfile et HTTP Range (206 Partial Content).
}
```

### Prérequis système sur OVH avant activation
1. **Dossier et permissions UNIX :**
   - Créer `/opt/almanak/data/micro_ouvert/qdj/{videos,audios,thumbnails}`.
   - Propriétaire et droits : `chown -R almanak:www-data /opt/almanak/data/micro_ouvert` et `chmod 2750 /opt/almanak/data/micro_ouvert` (fichiers en `0640` via `StockageMicroOuvert`) afin que Gunicorn (`almanak`) écrive et que Nginx (`www-data`, ou l'utilisateur worker effectif sur OVH) lise via `internal;` sans accès public direct.
2. **Variable d'environnement (`/etc/almanak/almanak.env`) :**
   - `MICRO_OUVERT_ROOT=/opt/almanak/data/micro_ouvert`
   - `MICRO_OUVERT_ACCEL_PREFIX=/_interne_micro_ouvert/` *(à n'activer qu'une fois `location /_interne_micro_ouvert/` validé par `nginx -t && systemctl reload nginx`)*.
3. **Validation obligatoire sur OVH avant bascule complète :**
   - Vérifier qu'une requête directe `GET https://almanak.neovillage.org/_interne_micro_ouvert/...` renvoie bien **404** (directive `internal;`).
   - Vérifier qu'une requête `GET` avec `Range: bytes=0-1` sur `/micro-ouvert/media/<id>/video/` renvoie **206 Partial Content** avec `Accept-Ranges: bytes` (indispensable pour Safari/iOS).
   - Vérifier que les en-têtes `Cache-Control`, `Vary: Cookie`, `X-Content-Type-Options: nosniff` et `Content-Security-Policy` émis par Django sont bien conservés dans la réponse finale Nginx (et que `X-Accel-Redirect` est bien consommé en interne).

---

## 4. Stratégie de migration réversible des anciens médias

**Principe fondamental : copie non destructive puis bascule, jamais `mv`, jamais suppression immédiate.**

### Étapes ordonnées (à exécuter ultérieurement lors du déploiement OVH)

1. **Sauvegarde préalable obligatoire :**
   - Tag Git + dump PostgreSQL (`pg_dump -Fc`) + sauvegarde de `/etc/nginx/sites-available/almanak` + inventaire de `/opt/almanak/data/media/qdj/`.
2. **Préparation du stockage privé & copie idempotente des anciens médias :**
   - Créer `/opt/almanak/data/micro_ouvert/qdj/{videos,audios,thumbnails}` (`almanak:www-data`, `2750`).
   - **Copier (ne pas déplacer)** l'existant : `rsync -a /opt/almanak/data/media/qdj/ /opt/almanak/data/micro_ouvert/qdj/` puis `chown -R almanak:www-data /opt/almanak/data/micro_ouvert` et `find /opt/almanak/data/micro_ouvert -type f -exec chmod 640 {} +`.
   - Vérifier le décompte et la taille totale entre source et copie.
3. **Activation Nginx du bloc `location /_interne_micro_ouvert/` (`internal;`) :**
   - Reporter le bloc `internal;` dans `/etc/nginx/sites-available/almanak`, valider par `nginx -t`, recharger `systemctl reload nginx`.
   - À ce stade, rien n'est encore cassé pour la version courante en prod.
4. **Déploiement applicatif + migration `0027` (0 SQL) :**
   - Déployer la nouvelle release avec `MICRO_OUVERT_ACCEL_PREFIX=/_interne_micro_ouvert/` et `MICRO_OUVERT_FALLBACK_MEDIA=0`.
   - `manage.py migrate` applique `0027_medias_prives_micro_ouvert` instantanément (zéro verrou SQL).
   - Tous les anciens médias (copiés à l'étape 2) et tous les nouveaux médias sont immédiatement servis depuis `MICRO_OUVERT_ROOT` via `/micro-ouvert/media/<id>/<kind>/`.
5. **Vérifications post-bascule :**
   - Lecture vidéo/audio (y compris Safari/iOS `Range 206`) sur d'anciens et de nouveaux médias.
   - Accès à un média privé en navigation privée → `404`.
   - Retrait de consentement → coupure `404` immédiate sur la même URL.
6. **Coupure de l'accès public résiduel à `/media/qdj/` :**
   - Activer dans Nginx :
     ```nginx
     location ^~ /media/qdj/ {
         return 404;
     }
     ```
   - `nginx -t && systemctl reload nginx`.
   - Conserver `/opt/almanak/data/media/qdj/` intact hors exposition (bloqué en 404 par Nginx) pendant une période d'observation (ex. 7 jours) avant archivage/purge explicite.

### Signalement explicite d'exposition temporaire éventuelle
- **Entre l'étape 2 et l'étape 6** (tant que `location ^~ /media/qdj/ { return 404; }` n'est pas actif dans Nginx), les **anciens** fichiers copiés qui demeurent dans `/opt/almanak/data/media/qdj/` restent théoriquement accessibles par leur ancienne URL `/media/qdj/...` si quelqu'un la connaissait déjà. Les **nouveaux** médias déposés après déploiement ne sont jamais écrits dans `/media/`.
- De même, si un opérateur activait temporairement `MICRO_OUVERT_FALLBACK_MEDIA=1` pour éviter l'étape 2 avant déploiement, cette compatibilité transitoire laisserait les anciens fichiers dans `/media/qdj/` exposés tant que Nginx sert `/media/qdj/`. **Recommandation :** effectuer la copie `rsync` à l'étape 2 *avant* la bascule, garder `MICRO_OUVERT_FALLBACK_MEDIA=0`, et activer `location ^~ /media/qdj/ { return 404; }` immédiatement après vérification (étape 6).

### Procédure de retour arrière (rollback)
1. Retirer `location ^~ /media/qdj/ { return 404; }` dans Nginx (si déjà activé) → `nginx -t && systemctl reload nginx`.
2. Revenir à la migration précédente : `manage.py migrate profiles 0026` (instantané, `0` SQL).
3. Rebasculer `/opt/almanak/current` vers la release précédente + `systemctl restart gunicorn`.
4. Les anciens médias n'ayant jamais été supprimés ni déplacés de `/opt/almanak/data/media/qdj/`, la release précédente retrouve immédiatement tous ses fichiers ; les éventuels nouveaux fichiers créés pendant l'incident restent préservés dans `/opt/almanak/data/micro_ouvert/`.
