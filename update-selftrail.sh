#!/usr/bin/env bash
# Mise à jour de Selftrail vers la dernière release GitHub.
# Lancé en root par l'unité systemd "<service>-update" quand l'application dépose le fichier <data>/update-request.
# Installé par install-journal.sh (ne pas l'exécuter depuis le dépôt).
set -uo pipefail

APP_NAME="${APP_NAME:-carnets-de-voyage}"
APP_USER="${APP_USER:-voyages}"
APP_DIR="${APP_DIR:-/opt/${APP_NAME}}"
DATA_DIR="${DATA_DIR:-${APP_DIR}/data}"
APP_PORT="${APP_PORT:-8000}"
REPO="Zoxtac/Selftrail"
REQUEST="$DATA_DIR/update-request"
STATUS="$DATA_DIR/update-status.json"
TAG_RE='^v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$'

status() { # status ETAT TAG "message sans guillemets"
    local tmp; tmp="$(mktemp)"
    printf '{"state":"%s","tag":"%s","message":"%s"}\n' "$1" "$2" "$3" > "$tmp"
    install -m 0640 -o "$APP_USER" -g "$APP_USER" "$tmp" "$STATUS"
    rm -f "$tmp"
}

WORK=""
TAG=""
cleanup() { [[ -n "$WORK" ]] && rm -rf "$WORK"; }
trap cleanup EXIT
fail() { echo "ERREUR : $1" >&2; status error "$TAG" "$1"; exit 1; }

# Le déclencheur est supprimé tout de suite (évite de relancer l'unité en boucle) ; son contenu est ignoré.
rm -f "$REQUEST"
status running "" "Recherche de la dernière version"

CURRENT="$(tr -d '[:space:]' < "$APP_DIR/app/VERSION" 2>/dev/null || echo 0.0.0)"
TAG="$(curl -fsS --max-time 20 -H 'Accept: application/vnd.github+json' "https://api.github.com/repos/${REPO}/releases/latest" \
    | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n1)"
[[ "$TAG" =~ $TAG_RE ]] || fail "Impossible de lire la dernière version sur GitHub"
if [[ "$(printf '%s\n%s\n' "${CURRENT}" "${TAG#v}" | sort -V | tail -n1)" == "$CURRENT" ]]; then
    status done "$TAG" "Déjà à jour"; exit 0
fi

status running "$TAG" "Téléchargement de $TAG"
WORK="$(mktemp -d)"
curl -fsSL --max-time 300 -o "$WORK/src.tar.gz" "https://github.com/${REPO}/archive/refs/tags/${TAG}.tar.gz" \
    || fail "Téléchargement de $TAG impossible"
mkdir "$WORK/src"
tar -xzf "$WORK/src.tar.gz" -C "$WORK/src" --strip-components=1 || fail "Archive de $TAG invalide"
for f in app/main.py app/index.html app/sw.js app/static requirements.txt; do
    [[ -e "$WORK/src/$f" ]] || fail "Archive de $TAG incomplète ($f manquant)"
done

status running "$TAG" "Copie de sécurité de la base"
install -d -m 0750 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR/backups"
DB_COPY="$DATA_DIR/backups/avant-maj-${CURRENT}-$(date +%Y%m%d-%H%M%S).db"
if [[ -f "$DATA_DIR/voyages.db" ]]; then
    "$APP_DIR/.venv/bin/python" - "$DATA_DIR/voyages.db" "$DB_COPY" <<'PY' || fail "Copie de sécurité de la base impossible"
import sqlite3, sys
src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
PY
    chown "$APP_USER:$APP_USER" "$DB_COPY"; chmod 0640 "$DB_COPY"
    ls -1t "$DATA_DIR/backups"/avant-maj-*.db 2>/dev/null | tail -n +6 | xargs -r rm -f
fi

status running "$TAG" "Installation de $TAG"
rm -rf "$APP_DIR/app.previous" "$APP_DIR/app.new"
cp -a "$APP_DIR/app" "$APP_DIR/app.previous"
cp -a "$APP_DIR/requirements.txt" "$APP_DIR/requirements.previous"
cp -r "$WORK/src/app" "$APP_DIR/app.new"
find "$APP_DIR/app.new" -name '__pycache__' -prune -exec rm -rf {} +
printf '%s\n' "${TAG#v}" > "$APP_DIR/app.new/VERSION"
chown -R root:root "$APP_DIR/app.new"

rollback() {
    echo "Retour à la version $CURRENT" >&2
    rm -rf "$APP_DIR/app"; mv "$APP_DIR/app.previous" "$APP_DIR/app"
    install -m 0644 "$APP_DIR/requirements.previous" "$APP_DIR/requirements.txt"
    "$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt" >/dev/null 2>&1 || true
    systemctl restart "$APP_NAME" || true
    fail "$1 : retour à la version $CURRENT"
}

rm -rf "$APP_DIR/app"; mv "$APP_DIR/app.new" "$APP_DIR/app"
install -m 0644 "$WORK/src/requirements.txt" "$APP_DIR/requirements.txt"
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt" || rollback "Installation des dépendances impossible"

systemctl restart "$APP_NAME" || rollback "Redémarrage impossible"
ok=0
for _ in $(seq 1 30); do
    if curl -fsS -m 3 "http://127.0.0.1:${APP_PORT}/api/version" >/dev/null 2>&1; then ok=1; break; fi
    sleep 1
done
[[ $ok -eq 1 ]] || rollback "Le service ne répond plus après la mise à jour"

rm -rf "$APP_DIR/app.previous" "$APP_DIR/requirements.previous"
# Le script lui-même peut évoluer : remplacement atomique (le script en cours garde son ancien fichier)
if [[ -f "$WORK/src/update-selftrail.sh" ]]; then
    install -m 0755 "$WORK/src/update-selftrail.sh" "$APP_DIR/update.sh.new" && mv -f "$APP_DIR/update.sh.new" "$APP_DIR/update.sh"
fi
status done "$TAG" "Mise à jour vers $TAG terminée"
echo "Mise à jour vers $TAG terminée"
