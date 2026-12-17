#!/usr/bin/env bash
# Installation de "Selftrail" dans un LXC Debian/Ubuntu (à exécuter en root DANS le conteneur).
#
# Déploiement type :
#   git clone <depot> && cd selftrail && sudo ./install-journal.sh
# Mise à jour :
#   git pull && sudo ./install-journal.sh      (config, données et certificat sont conservés)
#
# Options :
#   --force-cert   régénère le certificat HTTPS auto-signé (mode "generer" uniquement)
#   --cert-only    ne génère que les certificats (CERT_DIR=./certs ./install-journal.sh --cert-only)
#
# Le script demande : URL Immich, clé API Immich, nom de domaine, adresse IP, mode de certificat HTTPS.
# Mode non interactif : fournir IMMICH_URL, IMMICH_API_KEY, DOMAIN, SERVER_IP, CERT_MODE, CERT_DAYS en variables d'environnement.

set -euo pipefail

APP_NAME="carnets-de-voyage"
APP_USER="voyages"
APP_DIR="/opt/${APP_NAME}"               # tout est regroupé ici : code, données, config, certificat
DATA_DIR="${APP_DIR}/data"
FONTS_DIR="${APP_DIR}/fonts"             # polices du PDF (propriété root, lecture seule pour le service)
ENV_FILE="${APP_DIR}/.env"
CERT_DIR="${CERT_DIR:-${APP_DIR}/certs}"
CERT_DAYS="${CERT_DAYS:-36525}"          # ≈ 100 ans
APP_PORT=8000
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DOMAIN="${DOMAIN:-}"
SERVER_IP="${SERVER_IP:-}"
IMMICH_URL="${IMMICH_URL:-}"
IMMICH_API_KEY="${IMMICH_API_KEY:-}"
INSTALL_NGINX="${INSTALL_NGINX:-}"
CERT_MODE="${CERT_MODE:-}"

CERT_ONLY=0
FORCE_CERT=0
for arg in "$@"; do
    case "$arg" in
        --cert-only) CERT_ONLY=1 ;;
        --force-cert) FORCE_CERT=1 ;;
        *) echo "Option inconnue : $arg" >&2; exit 1 ;;
    esac
done

log()  { printf '[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }
warn() { printf '[%s] ATTENTION : %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die()  { printf '[%s] ERREUR : %s\n' "$(date +%H:%M:%S)" "$*" >&2; exit 1; }

check_environment() {
    [[ $EUID -eq 0 ]] || die "Ce script doit être exécuté en root."
    command -v apt-get >/dev/null || die "Distribution non supportée (apt-get requis : Debian/Ubuntu)."
    for f in app/main.py app/export_pdf.py app/index.html app/sw.js app/static requirements.txt update-selftrail.sh; do
        [[ -e "$SRC_DIR/$f" ]] || die "Fichier de l'application introuvable : $SRC_DIR/$f"
    done
    log "Sources de l'application : $SRC_DIR"
}

# Lit une valeur KEY="value" dans le .env existant (sans l'exécuter)
env_value() {
    [[ -f "$ENV_FILE" ]] || return 0
    sed -n "s/^$1=\"\(.*\)\"\$/\1/p" "$ENV_FILE" | head -n1
}

ask() { # ask VARIABLE "Question" [secret]
    local var="$1" question="$2" secret="${3:-}" current="${!1}" answer=""
    [[ -n "$current" ]] && return 0
    current="$(env_value "$var")"
    if [[ ! -t 0 ]]; then
        printf -v "$var" '%s' "$current"
        return 0
    fi
    if [[ -n "$secret" ]]; then
        if [[ -n "$current" ]]; then
            read -rsp "$question [Entrée = conserver la valeur actuelle] : " answer; echo
        else
            read -rsp "$question : " answer; echo
        fi
    else
        read -rp "$question${current:+ [$current]} : " answer
    fi
    printf -v "$var" '%s' "${answer:-$current}"
}

normalize_cert_mode() {
    local mode="$1"
    case "$mode" in
        "") echo "generer" ;;
        generer|g|auto|1) echo "generer" ;;
        existant|e|existing|2) echo "existant" ;;
        *) die "Mode de certificat invalide : $mode (acceptés : generer/g/auto/1 ou existant/e/existing/2)" ;;
    esac
}

require_domain_and_ip() {
    ask DOMAIN "Nom de domaine de l'application (ex: journal.exemple.lan)"
    ask SERVER_IP "Adresse IP du conteneur"
    while [[ -z "$DOMAIN" || -z "$SERVER_IP" ]]; do
        [[ -t 0 ]] || die "DOMAIN et SERVER_IP sont obligatoires (variables d'environnement en mode non interactif)."
        warn "Le nom de domaine et l'adresse IP sont obligatoires."
        ask DOMAIN "Nom de domaine de l'application (ex: journal.exemple.lan)"
        ask SERVER_IP "Adresse IP du conteneur"
    done
}

ask_config() {
    require_domain_and_ip
    ask IMMICH_URL "URL du serveur Immich (ex: http://adresse-immich:2283)"
    ask IMMICH_API_KEY "Clé API Immich (saisie masquée)" secret
    IMMICH_URL="${IMMICH_URL%/}"
    if [[ -z "$IMMICH_URL" || -z "$IMMICH_API_KEY" ]]; then
        warn "URL ou clé API Immich manquante : les photos Immich ne fonctionneront pas tant que $ENV_FILE n'est pas complété."
    fi
    ask INSTALL_NGINX "Installer nginx et générer HTTPS ? (oui/non)"
    INSTALL_NGINX="${INSTALL_NGINX,,}"
    case "$INSTALL_NGINX" in
        oui|o|yes|y|1) INSTALL_NGINX="oui" ;;
        non|n|no|0) INSTALL_NGINX="non" ;;
        *) die "Réponse invalide pour nginx : $INSTALL_NGINX (acceptés : oui/o/yes/y/1 ou non/n/no/0)" ;;
    esac
    if [[ "$INSTALL_NGINX" == "oui" ]]; then
        ask CERT_MODE "Certificat HTTPS : générer un certificat auto-signé de 100 ans ou utiliser un certificat existant ? (generer/existant)"
        CERT_MODE="$(normalize_cert_mode "$CERT_MODE")"
    else
        CERT_MODE="generer"
    fi
}

check_immich() {
    [[ -n "$IMMICH_URL" && -n "$IMMICH_API_KEY" ]] || return 0
    local code
    # Même route que l'application (permission asset.read) : /api/users/me exigerait user.read.
    code="$(curl -s -m 8 -o /dev/null -w '%{http_code}' -X POST \
        -H "x-api-key: ${IMMICH_API_KEY}" -H "Content-Type: application/json" \
        -d '{"size":1,"type":"IMAGE"}' "${IMMICH_URL}/api/search/metadata" || true)"
    # Immich renvoie 200 ou 201 selon la version.
    if [[ "$code" == "200" || "$code" == "201" ]]; then
        log "Connexion à Immich validée."
    else
        warn "Immich ne répond pas correctement (code HTTP : ${code:-000}). Vérifie l'URL et la clé dans $ENV_FILE."
    fi
}

check_ip() {
    if ip -4 addr show 2>/dev/null | grep -qw "$SERVER_IP"; then
        log "Adresse IP $SERVER_IP présente sur ce conteneur."
    else
        warn "L'adresse $SERVER_IP n'est pas configurée sur ce conteneur (à régler dans la configuration réseau du LXC Proxmox)."
    fi
}

install_packages() {
    log "Installation des paquets (nginx, python3, venv, openssl, curl)..."
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends nginx python3 python3-venv openssl curl ca-certificates >/dev/null
}

create_user_and_dirs() {
    if id "$APP_USER" >/dev/null 2>&1; then
        log "Utilisateur système '$APP_USER' déjà présent."
    else
        log "Création de l'utilisateur système '$APP_USER'..."
        useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$APP_USER"
    fi
    install -d -m 0755 "$APP_DIR"
    install -d -m 0750 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR" "$DATA_DIR/booking_photos"
}

deploy_app() {
    log "Déploiement du code dans $APP_DIR (propriété root, lecture seule pour le service)..."
    rm -rf "$APP_DIR/app"
    cp -r "$SRC_DIR/app" "$APP_DIR/app"
    find "$APP_DIR/app" -name '__pycache__' -prune -exec rm -rf {} +
    install -m 0644 "$SRC_DIR/requirements.txt" "$APP_DIR/requirements.txt"
    chown -R root:root "$APP_DIR/app" "$APP_DIR/requirements.txt"
    # Nettoyage de l'ancienne disposition à plat (versions précédentes du script)
    rm -rf "$APP_DIR/main.py" "$APP_DIR/export_pdf.py" "$APP_DIR/index.html" "$APP_DIR/sw.js" "$APP_DIR/static"

    if [[ ! -f "$DATA_DIR/voyages.db" && -f "$SRC_DIR/voyages.db" ]]; then
        log "Import de la base existante voyages.db vers $DATA_DIR..."
        install -m 0640 -o "$APP_USER" -g "$APP_USER" "$SRC_DIR/voyages.db" "$DATA_DIR/voyages.db"
        if [[ -d "$SRC_DIR/booking_photos" ]]; then
            cp -r "$SRC_DIR/booking_photos/." "$DATA_DIR/booking_photos/"
            chown -R "$APP_USER:$APP_USER" "$DATA_DIR/booking_photos"
        fi
    fi
}

setup_venv() {
    if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
        log "Création de l'environnement virtuel Python..."
        python3 -m venv "$APP_DIR/.venv"
    fi
    log "Installation des dépendances Python (requirements.txt)..."
    "$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
    "$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
}

install_fonts() {
    log "Téléchargement des polices du PDF et des icônes (~10 Mo, une seule fois) dans $FONTS_DIR..."
    install -d -m 0755 "$FONTS_DIR"
    if ! FONTS_DIR="$FONTS_DIR" "$APP_DIR/.venv/bin/python" "$APP_DIR/app/pdf_fonts.py"; then
        warn "Certaines polices n'ont pas pu être téléchargées : l'interface et le PDF utiliseront des polices de repli. Relancer le script pour réessayer."
    fi
}

write_env() {
    log "Écriture de $ENV_FILE (permissions 600)..."
    install -m 0600 /dev/null "$ENV_FILE"
    cat > "$ENV_FILE" <<EOF
IMMICH_URL="$IMMICH_URL"
IMMICH_API_KEY="$IMMICH_API_KEY"
DOMAIN="$DOMAIN"
SERVER_IP="$SERVER_IP"
CERT_MODE="$CERT_MODE"
DB_PATH="$DATA_DIR/voyages.db"
BOOKING_PHOTOS_DIR="$DATA_DIR/booking_photos"
FONTS_DIR="$FONTS_DIR"
SELFTRAIL_UPDATER="1"
EOF
}

generate_certs() {
    install -d -m 0755 "$CERT_DIR"

    # Ancienne version du script : autorité locale + certificat serveur, remplacée par un auto-signé unique
    if [[ -f "$CERT_DIR/ca.key" ]]; then
        log "Ancienne autorité locale détectée : remplacement par un certificat auto-signé."
        rm -f "$CERT_DIR"/ca.* "$CERT_DIR"/fullchain.crt "$CERT_DIR"/server.crt "$CERT_DIR"/server.key
        FORCE_CERT=1
    fi

    if [[ "$CERT_MODE" == "generer" ]]; then
        if [[ $FORCE_CERT -eq 1 || ! -f "$CERT_DIR/server.crt" || ! -f "$CERT_DIR/server.key" ]]; then
            log "Génération du certificat auto-signé pour $DOMAIN / $SERVER_IP ($CERT_DAYS jours)..."
            openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days "$CERT_DAYS" \
                -keyout "$CERT_DIR/server.key" -out "$CERT_DIR/server.crt" \
                -subj "/CN=${DOMAIN}" \
                -addext "basicConstraints=critical,CA:TRUE" \
                -addext "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign" \
                -addext "extendedKeyUsage=serverAuth" \
                -addext "subjectAltName=DNS:${DOMAIN},IP:${SERVER_IP}" 2>/dev/null
        else
            log "Certificat existant conservé (utilise --force-cert pour le régénérer)."
        fi
        chmod 0600 "$CERT_DIR/server.key"
        chmod 0644 "$CERT_DIR/server.crt"
        log "Validité du certificat : $(openssl x509 -in "$CERT_DIR/server.crt" -noout -enddate)"
        log "Empreinte SHA-256 : $(openssl x509 -in "$CERT_DIR/server.crt" -noout -fingerprint -sha256)"
    else
        use_existing_cert
    fi
}

use_existing_cert() {
    install -d -m 0755 "$CERT_DIR"
    
    local crt_file="$CERT_DIR/server.crt"
    local key_file="$CERT_DIR/server.key"
    
    log "Mode certificat existant : utilisation d'un certificat personnel."
    log "Emplacements attendus :"
    log "  Certificat (+ chaîne si besoin) : $crt_file"
    log "  Clé privée : $key_file"
    log "Exemple de copie (depuis la machine Proxmox) :"
    log "  scp /chemin/local/server.crt root@\$CONTAINER_IP:$crt_file"
    log "  scp /chemin/local/server.key root@\$CONTAINER_IP:$key_file"
    log "  ou (depuis le LXC) :"
    log "  pct push <container-id> /chemin/local/server.crt $crt_file"
    log "  pct push <container-id> /chemin/local/server.key $key_file"
    
    if [[ -t 0 ]]; then
        while [[ ! -f "$crt_file" || ! -f "$key_file" ]]; do
            read -rp "Appuyez sur Entrée quand les fichiers sont en place... " dummy
        done
    else
        [[ -f "$crt_file" ]] || die "Fichier certificat introuvable en mode non interactif : $crt_file"
        [[ -f "$key_file" ]] || die "Fichier clé introuvable en mode non interactif : $key_file"
    fi
    
    [[ -r "$crt_file" ]] || die "Le certificat n'est pas lisible : $crt_file"
    [[ -r "$key_file" ]] || die "La clé privée n'est pas lisible : $key_file"
    
    openssl x509 -in "$crt_file" -noout >/dev/null || die "Le certificat n'est pas valide : $crt_file"
    
    local crt_pubkey key_pubkey
    crt_pubkey="$(openssl x509 -in "$crt_file" -noout -pubkey 2>/dev/null)"
    key_pubkey="$(openssl pkey -in "$key_file" -pubout 2>/dev/null)"
    [[ "$crt_pubkey" == "$key_pubkey" ]] || die "Clé et certificat ne correspondent pas."
    
    if openssl x509 -checkend 0 -noout -in "$crt_file" >/dev/null 2>&1; then
        log "Certificat valide."
    else
        warn "Certificat expiré !"
    fi
    
    if ! openssl x509 -checkend $((30 * 86400)) -noout -in "$crt_file" >/dev/null 2>&1; then
        warn "Certificat expira bientôt (< 30 jours)."
    fi
    
    chmod 0600 "$key_file"
    chmod 0644 "$crt_file"
    log "Validité du certificat : $(openssl x509 -in "$crt_file" -noout -enddate)"
    log "Empreinte SHA-256 : $(openssl x509 -in "$crt_file" -noout -fingerprint -sha256)"
}

configure_service() {
    log "Création du service systemd $APP_NAME..."
    cat > "/etc/systemd/system/${APP_NAME}.service" <<EOF
[Unit]
Description=Selftrail (FastAPI)
After=network.target

[Service]
User=${APP_USER}
Group=${APP_USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=${ENV_FILE}
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=${APP_DIR}/.venv/bin/uvicorn main:app --app-dir ${APP_DIR}/app --host 127.0.0.1 --port ${APP_PORT} --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=${DATA_DIR}

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable "$APP_NAME" >/dev/null 2>&1
    systemctl restart "$APP_NAME"
}

# Mise à jour depuis l'application : le service web (sans droits) dépose DATA_DIR/update-request,
# cette unité root surveille le fichier et lance update.sh (téléchargement de la dernière release GitHub).
configure_updater() {
    log "Installation du service de mise à jour..."
    install -m 0755 -o root -g root "$SRC_DIR/update-selftrail.sh" "$APP_DIR/update.sh"
    cat > "/etc/systemd/system/${APP_NAME}-update.service" <<EOF
[Unit]
Description=Mise à jour de Selftrail

[Service]
Type=oneshot
Environment=APP_NAME=${APP_NAME}
Environment=APP_USER=${APP_USER}
Environment=APP_DIR=${APP_DIR}
Environment=DATA_DIR=${DATA_DIR}
Environment=APP_PORT=${APP_PORT}
ExecStart=${APP_DIR}/update.sh
EOF
    cat > "/etc/systemd/system/${APP_NAME}-update.path" <<EOF
[Unit]
Description=Surveille les demandes de mise à jour de Selftrail

[Path]
PathExists=${DATA_DIR}/update-request
Unit=${APP_NAME}-update.service

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --now "${APP_NAME}-update.path" >/dev/null 2>&1
}

configure_nginx() {
    log "Configuration de nginx (HTTPS + redirection HTTP)..."
    cat > "/etc/nginx/sites-available/${APP_NAME}" <<'EOF'
server {
    listen 80;
    server_name @DOMAIN@ @IP@;
    return 301 https://@DOMAIN@$request_uri;
}

server {
    listen 443 ssl http2;
    server_name @DOMAIN@ @IP@;

    ssl_certificate     @CERT_DIR@/server.crt;
    ssl_certificate_key @CERT_DIR@/server.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:1m;
    ssl_session_timeout 1d;

    client_max_body_size 25m;
    add_header X-Content-Type-Options nosniff always;
    add_header Referrer-Policy strict-origin-when-cross-origin always;

    # Certificat public, à installer sur l'iPhone
    location = /certificat.crt {
        alias @CERT_DIR@/server.crt;
        default_type application/x-x509-ca-cert;
    }

    # Sauvegarde / restauration : archives volumineuses et traitement plus long
    location ~ ^/api/(backup|restore)$ {
        client_max_body_size 1g;
        proxy_request_buffering off;
        proxy_pass http://127.0.0.1:@PORT@;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }

    location / {
        proxy_pass http://127.0.0.1:@PORT@;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 60s;
    }
}
EOF
    sed -i -e "s|@DOMAIN@|${DOMAIN}|g" -e "s|@IP@|${SERVER_IP}|g" \
           -e "s|@CERT_DIR@|${CERT_DIR}|g" -e "s|@PORT@|${APP_PORT}|g" \
           "/etc/nginx/sites-available/${APP_NAME}"
    ln -sf "/etc/nginx/sites-available/${APP_NAME}" "/etc/nginx/sites-enabled/${APP_NAME}"
    rm -f /etc/nginx/sites-enabled/default
    nginx -t
    systemctl enable nginx >/dev/null 2>&1
    systemctl restart nginx
}

verify() {
    log "Vérification du service applicatif..."
    local i
    for i in $(seq 1 15); do
        curl -fsS -o /dev/null "http://127.0.0.1:${APP_PORT}/manifest.webmanifest" && break
        [[ $i -eq 15 ]] && { journalctl -u "$APP_NAME" -n 20 --no-pager >&2; die "L'application ne répond pas sur le port ${APP_PORT}."; }
        sleep 1
    done
    log "Vérification du HTTPS via nginx..."
    local code
    code="$(curl -sk -o /dev/null -w '%{http_code}' --resolve "${DOMAIN}:443:127.0.0.1" "https://${DOMAIN}/voyages")"
    [[ "$code" == "200" ]] || die "HTTPS KO (code HTTP : $code)."
    code="$(curl -s --cacert "$CERT_DIR/server.crt" -o /dev/null -w '%{http_code}' --resolve "${DOMAIN}:443:127.0.0.1" "https://${DOMAIN}/sw.js")"
    [[ "$code" == "200" ]] || die "Le certificat n'est pas valide pour ${DOMAIN} (code : $code)."
}

print_summary() {
    cat <<EOF

=====================================================================
 Installation terminée
=====================================================================
 URL de l'application : https://${DOMAIN}/voyages   (ou https://${SERVER_IP}/voyages)
 Données              : ${DATA_DIR}
 Configuration Immich : ${ENV_FILE}
 Mode certificat      : ${CERT_MODE}
 Chemin certificat    : ${CERT_DIR}
 Logs                 : journalctl -u ${APP_NAME} -f

 À faire une seule fois :
  1. DNS : faire pointer ${DOMAIN} vers ${SERVER_IP} (DNS local / routeur).
EOF
    if [[ "$CERT_MODE" == "generer" ]]; then
        cat <<EOF
  2. iPhone : ouvrir https://${SERVER_IP}/certificat.crt dans Safari, accepter le
     téléchargement du profil, l'installer (Réglages > Profil téléchargé),
     puis l'activer dans Réglages > Général > Informations >
     Réglages des certificats de confiance.
  3. Ouvrir https://${DOMAIN}/voyages dans Safari, puis Partager >
     "Sur l'écran d'accueil".
EOF
    else
        cat <<EOF
  2. Installation du certificat sur le téléphone : nécessaire uniquement si l'autorité
     n'est pas publique. Télécharger et installer le certificat via Réglages si besoin.
  3. Ouvrir https://${DOMAIN}/voyages dans Safari, puis Partager >
     "Sur l'écran d'accueil".
EOF
    fi
    cat <<EOF
=====================================================================
EOF
}

main() {
    if [[ $CERT_ONLY -eq 1 ]]; then
        require_domain_and_ip
        ask INSTALL_NGINX "Installer nginx et générer HTTPS ? (oui/non)"
        INSTALL_NGINX="${INSTALL_NGINX,,}"
        case "$INSTALL_NGINX" in
            oui|o|yes|y|1) INSTALL_NGINX="oui" ;;
            non|n|no|0) INSTALL_NGINX="non" ;;
            *) die "Réponse invalide pour nginx : $INSTALL_NGINX (acceptés : oui/o/yes/y/1 ou non/n/no/0)" ;;
        esac
        if [[ "$INSTALL_NGINX" == "oui" ]]; then
            ask CERT_MODE "Certificat HTTPS : générer un certificat auto-signé de 100 ans ou utiliser un certificat existant ? (generer/existant)"
            CERT_MODE="$(normalize_cert_mode "$CERT_MODE")"
        else
            CERT_MODE="generer"
        fi
        generate_certs
        exit 0
    fi
    check_environment
    ask_config
    check_ip
    check_immich
    if [[ "$INSTALL_NGINX" == "oui" ]]; then
        install_packages
    else
        log "Installation de Python et dépendances (nginx exclu)..."
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq
        apt-get install -y -qq --no-install-recommends python3 python3-venv curl ca-certificates >/dev/null
    fi
    create_user_and_dirs
    deploy_app
    setup_venv
    install_fonts
    write_env
    if [[ "$INSTALL_NGINX" == "oui" ]]; then
        generate_certs
        configure_service
        configure_updater
        configure_nginx
        verify
    else
        log "nginx et certificat HTTPS non installés (--cert-only pour les générer ultérieurement)."
        systemctl daemon-reload
        systemctl enable "$APP_NAME" >/dev/null 2>&1
        systemctl restart "$APP_NAME"
        configure_updater
    fi
    print_summary
}

main
