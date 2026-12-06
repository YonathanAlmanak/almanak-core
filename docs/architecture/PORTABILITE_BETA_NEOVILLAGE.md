# Portabilité des données du bêta NeoVillage (`test.neovillage.org` → environnement officiel)

Ce document décrit le mécanisme reproductible préparé pour transférer, le moment venu, les comptes, fiches personnelles, chaînes de parrainage et contributions audiovisuelles recueillis pendant le bêta privé sur `https://test.neovillage.org/` vers l'environnement officiel alimentant `neovillage.org`.

> **Aucun transfert immédiat n'est exécuté vers la production.** La base `almanak_production` demeure strictement intacte pendant toute la durée du bêta.

---

## 1. Différences de schéma entre le staging (`0028`) et la production actuelle (`0026`)

| Élément | Production actuelle (`main`, `0026`) | Staging bêta (`micro-ouvert-instagramable`, `0028`) | Action requise avant importation officielle |
|---|---|---|---|
| Stockage des médias `ReponseQDJ` (`audio`, `video`, `thumbnail`) | `FileSystemStorage` sous `/media/qdj/...` | `StockageMicroOuvert` hors `/media/` dans `MICRO_OUVERT_ROOT` (`0027_medias_prives_micro_ouvert`) | Déployer la configuration `MICRO_OUVERT_ROOT` + bloc Nginx `internal;` + migration `0027` |
| `UserProfile.bio_courte` (« Qui suis-je? ») | `varchar(280)` | `varchar(600)` (`0028_neo_village_fiche_et_parrainage`) | Appliquer la migration additive `0028` |
| `Invitation.nom_complet` et `Invitation.village` | Colonnes absentes | `varchar(120)` et `varchar(100)` (`0028_neo_village_fiche_et_parrainage`) | Appliquer la migration additive `0028` |
| `UserProfile.parrain` | Présent (`0020_collaborateur`) | Présent (inchangé) | Aucune modification supplémentaire |
| `ReponseQDJ.consent_profil` / `consent_accueil` / `publie` | Présents (`0014`) | Présents (inchangés) | Aucune modification supplémentaire |

La commande d'importation vérifie automatiquement que `MICRO_OUVERT_ROOT` est séparé de `MEDIA_ROOT` et que les migrations `0027` et `0028` sont appliquées sur la base cible **avant toute écriture**.

---

## 2. Contenu de l'archive d'exportation (`.tar.gz`)

L'outil `profiles/portabilite_beta.py` génère une archive `.tar.gz` contenant :
- `manifest.json` (`schema_version = "neovillage-beta-v1"`) :
  - **Membres & profils :** `username`, `email`, empreinte PBKDF2 `password` (les membres conservent leur mot de passe), `first_name` (prénom public), `last_name` (nom complet privé), `village`, `lat`/`lon`, `bio_courte` (« Qui suis-je? » jusqu'à 600 car.), `parrain`, dates d'inscription et d'acceptation.
  - **Invitations :** `jeton` unique, créateur (`parrain`), prénom/village/courriel, `utilisee_par`, horodatages `created` et `utilisee_le`.
  - **Contributions Micro Ouvert (`ReponseQDJ`) & résonances :** `question_id`, `question_texte`, `corps`, `citation`, `created`, et les trois drapeaux booléens explicites `publie`, `consent_profil`, `consent_accueil`.
- `fichiers/media/...` : photos de profil publiques (`UserProfile.photo`), accompagnées de leur taille et de leur empreinte `SHA-256`.
- `fichiers/micro_ouvert/...` : vidéos, vocaux et vignettes privés/protégés (`ReponseQDJ`), accompagnés de leur taille et de leur empreinte `SHA-256`.

---

## 3. Garanties de sécurité, de confidentialité et d'idempotence

1. **Zéro publication accidentelle d'un contenu privé :** `publie`, `consent_profil` et `consent_accueil` doivent être des booléens explicites dans `manifest.json` (aucun repli permissif à `True` n'existe). Une réponse gardée privée (`consent_profil=False`) reste privée après importation.
2. **Cloisonnement physique des médias :** tout binaire de `zone="micro_ouvert"` est extrait uniquement dans `settings.MICRO_OUVERT_ROOT` (permissions `0640`, hors `/media/`). Toute tentative de traversée (`..`, chemin absolu, lien symbolique) ou d'altération `SHA-256` interrompt la validation avant ouverture de transaction.
3. **Absence de doublons (idempotence) :**
   - Comptes réconciliés par `email` (insensible à la casse) puis `username`, avec table de correspondance `source_user_id → User cible` préservant 100 % des liens `parrain` en deux passes atomiques.
   - `Invitation` réconciliée par `jeton` unique (`update_or_create`).
   - `ReponseQDJ` réconciliée par clé unique `(user, question_id)`.
   - Relancer l'importation plusieurs fois sur la même archive ne crée aucun doublon ni en base ni sur disque.
4. **Protection des rôles :** aucun compte issu du bêta ne peut écraser ni rétrograder un compte `admin` ou `superadmin` existant sur la cible, ni s'octroyer un rôle d'administration.

---

## 4. Procédure opératoire reproductible (le moment venu)

### Étape A — Exporter les données réelles depuis `test.neovillage.org`
Exclut par défaut les trois comptes fictifs initiaux (`demo_village,camille_demo,leo_demo`) :

```bash
set -a && source /etc/almanak/staging.env && set +a
cd /opt/almanak-staging/app
sudo -E -u almanak /opt/almanak-staging/venv/bin/python manage.py exporter_beta_neovillage \
  --settings=config.settings_staging \
  --sortie=/var/backups/neovillage-beta-$(date +%F).tar.gz
```

### Étape B — Valider à blanc sur l'environnement officiel (sans écriture)
Une fois la branche intégrant les migrations `0027` et `0028` déployée sur l'environnement officiel :

```bash
sudo -E -u almanak /opt/almanak/venv/bin/python manage.py importer_beta_neovillage \
  --archive=/var/backups/neovillage-beta-YYYY-MM-DD.tar.gz \
  --valider-seulement
```

### Étape C — Importer dans une transaction atomique (après sauvegarde PostgreSQL préalable)

```bash
pg_dump -Fc almanak_production > /var/backups/almanak_production_avant_import_$(date +%F).dump
sudo -E -u almanak /opt/almanak/venv/bin/python manage.py importer_beta_neovillage \
  --archive=/var/backups/neovillage-beta-YYYY-MM-DD.tar.gz
```
