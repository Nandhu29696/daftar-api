#!/usr/bin/env bash
# Deploy the API to the VPS.  Run from the repo root in Git Bash:
#
#   bash deploy/deploy.sh <ssh-user>@<server-ip> <api-domain> [uat|prod] [web-domain]
#
# The web app (D-046) is served on web-domain; default: the API domain with "api." -> "app.".
# Upload the web build itself with the app repo's scripts/deploy-web.sh.
#
# Copies the API code and the compose files, uploads .env.<env> as the server's
# settings file (inside a folder only the deploy user can open), then builds and restarts the containers.
set -euo pipefail

TARGET=${1:?usage: deploy.sh user@host api-domain [uat|prod]}
DOMAIN=${2:?usage: deploy.sh user@host api-domain [uat|prod]}
ENV_NAME=${3:-uat}
WEB_DOMAIN=${4:-${DOMAIN/#api./app.}}
SETTINGS=".env.${ENV_NAME}"
REMOTE_DIR="/opt/daftar"

[ -f "$SETTINGS" ] || { echo "Missing $SETTINGS"; exit 1; }

# Which code goes live. Deploying something other than the latest main is the usual mistake.
BRANCH=$(git rev-parse --abbrev-ref HEAD)
BUILD_SHA=$(git rev-parse --short HEAD)
git fetch -q origin main 2>/dev/null || true
if [ "$BRANCH" != "main" ] || [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main 2>/dev/null)" ]; then
  echo "WARNING: deploying $BRANCH @ $BUILD_SHA, which is not the latest origin/main."
  echo "         To deploy main: git checkout main && git pull, then run this again."
  read -r -p "Deploy anyway? [y/N] " answer
  [ "$answer" = "y" ] || exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  BUILD_SHA="$BUILD_SHA+dirty"
  echo "Note: uncommitted changes are included ($BUILD_SHA)."
fi
echo "==> Deploying $BRANCH @ $BUILD_SHA"

echo "==> Packing API code"
tar -czf /tmp/daftar-api.tgz \
  --exclude='.env' --exclude='.env.*' --exclude='.venv' --exclude='__pycache__' \
  --exclude='*.egg-info' --exclude='.pytest_cache' --exclude='.ruff_cache' \
  --exclude='./.git' --exclude='./secrets' --exclude='./eval' --exclude='./supabase' \
  --exclude='./deploy' --exclude='./tests' -C . .

echo "==> Uploading to $TARGET:$REMOTE_DIR"
ssh "$TARGET" "sudo mkdir -p $REMOTE_DIR/api $REMOTE_DIR/secrets $REMOTE_DIR/web && sudo chown -R \$(id -un) $REMOTE_DIR && chmod 700 $REMOTE_DIR/secrets"
scp -q /tmp/daftar-api.tgz deploy/docker-compose.yml deploy/Caddyfile "$TARGET:$REMOTE_DIR/"
scp -q "$SETTINGS" "$TARGET:$REMOTE_DIR/secrets/api.env"
# Push reminders (D-051): the Firebase service-account key, if present on this PC.
if [ -f secrets/firebase-service-account.json ]; then
  scp -q secrets/firebase-service-account.json "$TARGET:$REMOTE_DIR/secrets/firebase-service-account.json"
else
  echo "    (no secrets/firebase-service-account.json: push reminders stay off on the server)"
  ssh "$TARGET" "touch $REMOTE_DIR/secrets/firebase-service-account.json"
fi
rm -f /tmp/daftar-api.tgz

echo "==> Building and starting"
ssh "$TARGET" "set -e; cd $REMOTE_DIR && chmod 644 secrets/api.env secrets/firebase-service-account.json && rm -rf api/* && tar -xzf daftar-api.tgz -C api && rm daftar-api.tgz && \
  printf 'API_DOMAIN=%s\nWEB_DOMAIN=%s\nDAFTAR_ENV=%s\nBUILD_SHA=%s\n' '$DOMAIN' '$WEB_DOMAIN' '$ENV_NAME' '$BUILD_SHA' > .env && \
  sudo docker compose up -d --build && sudo docker compose ps"

echo "==> Checking https://$DOMAIN/health"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if HEALTH=$(curl -fsS "https://$DOMAIN/health"); then
    echo "$HEALTH"
    case "$HEALTH" in
      *"\"$BUILD_SHA\""*) echo "Deployed $BUILD_SHA."; exit 0 ;;
      *) echo "Health answers, but not with $BUILD_SHA yet (an old container still running?)" ;;
    esac
  fi
  sleep 6
done
echo "Health check did not pass yet. On the server: cd $REMOTE_DIR && sudo docker compose logs --tail 50"
exit 1
