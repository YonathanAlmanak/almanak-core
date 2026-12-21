#!/bin/bash
# Déploiement sur /opt/almanak — à lancer en tant que root
# Usage : bash deploy.sh [branche]  (défaut : branche par défaut du dépôt)
set -e

BRANCH="${1:-}"
ENV_FILE="/etc/almanak/almanak.env"
APP_DIR="/opt/almanak"
VENV="$APP_DIR/venv"
RELEASE="$APP_DIR/releases/$(date +%Y%m%d_%H%M%S)"
CURRENT="$APP_DIR/current"
REPO="https://github.com/YonathanAlmanak/almanak-core.git"

# Charger les variables d'environnement (DB_PASSWORD, SECRET_KEY, etc.)
if [ -f "$ENV_FILE" ]; then
  set -a
  source "$ENV_FILE"
  set +a
else
  echo "AVERTISSEMENT : $ENV_FILE introuvable"
fi

echo "==> Clonage dans $RELEASE"
if [ -n "$BRANCH" ]; then
  git clone --depth 1 --branch "$BRANCH" "$REPO" "$RELEASE"
else
  git clone --depth 1 "$REPO" "$RELEASE"
fi

echo "==> Dossier media persistant"
MEDIA_DIR="$APP_DIR/data/media"
mkdir -p "$MEDIA_DIR/photos" "$MEDIA_DIR/bannieres" "$MEDIA_DIR/qdj/videos" "$MEDIA_DIR/qdj/thumbnails" "$MEDIA_DIR/qdj/audios"
chown -R almanak:almanak "$MEDIA_DIR"
# Dépôts des collaborateurs : dossier protégé, jamais servi directement par nginx
mkdir -p "$APP_DIR/data/depots"
chown -R almanak:almanak "$APP_DIR/data/depots"
chmod 750 "$APP_DIR/data/depots"
# Médias privés du Micro Ouvert : servis seulement par Django, jamais par nginx
mkdir -p "$APP_DIR/data/micro_ouvert"
chown -R almanak:almanak "$APP_DIR/data/micro_ouvert"
chmod 750 "$APP_DIR/data/micro_ouvert"
# Médias privés des retours bêta / revue du site : servis seulement par Django
mkdir -p "$APP_DIR/data/revue_site"
chown -R almanak:almanak "$APP_DIR/data/revue_site"
chmod 750 "$APP_DIR/data/revue_site"
# Médias privés du Mur des pionniers : servis selon visibilité interne/publique par Django
mkdir -p "$APP_DIR/data/mur"
chown -R almanak:almanak "$APP_DIR/data/mur"
chmod 750 "$APP_DIR/data/mur"
ln -sfn "$MEDIA_DIR" "$RELEASE/media"

echo "==> Installation des dépendances"
"$VENV/bin/pip" install --quiet -r "$RELEASE/requirements.txt"

echo "==> Migrations"
"$VENV/bin/python" "$RELEASE/manage.py" migrate --settings=config.settings

echo "==> Fichiers statiques"
"$VENV/bin/python" "$RELEASE/manage.py" collectstatic --no-input --settings=config.settings

echo "==> Bascule du lien current"
ln -sfn "$RELEASE" "$CURRENT"

echo "==> Redémarrage Gunicorn"
systemctl restart gunicorn

echo "==> Voûtes manquantes et dépôts en attente"
sudo -E -u almanak "$VENV/bin/python" "$RELEASE/manage.py" reparer_voutes --settings=config.settings || echo "AVERTISSEMENT : voûtes à revoir"

echo "==> Déploiement terminé : $RELEASE"
