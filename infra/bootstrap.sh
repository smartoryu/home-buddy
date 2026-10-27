#!/usr/bin/env bash
# Bootstrap a fresh Debian/Ubuntu VPS for Home Buddy.
#
#   sudo DEPLOY_PUBKEY="ssh-ed25519 AAAA..." ./infra/bootstrap.sh
#
# Safe to re-run: every step checks before it changes anything. Nothing here is specific to the
# bot — it sets up Docker, a deploy user, a firewall, unattended upgrades, 2 GB of swap and an
# image-prune cron, which is the whole "infra tooling" answer for one 1 GB box.
#
# Deliberately NOT here: Caddy (long polling needs no inbound HTTP), Kubernetes, a metrics stack.
# 1 GB of RAM has no room for tools that are not the product.

set -euo pipefail

DOMAIN_USER="${DOMAIN_USER:-deploy}"
APP_DIR="${APP_DIR:-/srv/home-buddy}"
SWAP_SIZE="${SWAP_SIZE:-2G}"
SSH_PORT="${SSH_PORT:-22}"
DEPLOY_PUBKEY="${DEPLOY_PUBKEY:-}"

log() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
warn() { printf '\033[33m!! %s\033[0m\n' "$*"; }

if [ "$(id -u)" -ne 0 ]; then
    echo "run this as root (sudo)" >&2
    exit 1
fi

export DEBIAN_FRONTEND=noninteractive

log "base packages"
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg git ufw fail2ban unattended-upgrades \
    apt-listchanges jq restic >/dev/null

log "docker engine + compose plugin"
if ! command -v docker >/dev/null 2>&1; then
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/$(. /etc/os-release && echo "$ID")/gpg \
        | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
    chmod a+r /etc/apt/keyrings/docker.gpg
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/$(. /etc/os-release && echo "$ID") \
$(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
    apt-get update -qq
    apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin \
        docker-compose-plugin >/dev/null
else
    echo "docker already installed: $(docker --version)"
fi

log "docker daemon hardening"
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'JSON'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" },
  "live-restore": true
}
JSON
systemctl enable --now docker >/dev/null
systemctl restart docker

log "deploy user: ${DOMAIN_USER}"
if ! id "$DOMAIN_USER" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash "$DOMAIN_USER"
fi
usermod -aG docker "$DOMAIN_USER"

if [ -n "$DEPLOY_PUBKEY" ]; then
    install -d -m 700 -o "$DOMAIN_USER" -g "$DOMAIN_USER" "/home/${DOMAIN_USER}/.ssh"
    touch "/home/${DOMAIN_USER}/.ssh/authorized_keys"
    chmod 600 "/home/${DOMAIN_USER}/.ssh/authorized_keys"
    if ! grep -qF "$DEPLOY_PUBKEY" "/home/${DOMAIN_USER}/.ssh/authorized_keys"; then
        echo "$DEPLOY_PUBKEY" >> "/home/${DOMAIN_USER}/.ssh/authorized_keys"
        echo "public key added"
    else
        echo "public key already present"
    fi
    chown -R "$DOMAIN_USER:$DOMAIN_USER" "/home/${DOMAIN_USER}/.ssh"
else
    warn "DEPLOY_PUBKEY is empty — add the CI key to /home/${DOMAIN_USER}/.ssh/authorized_keys"
fi

log "sshd: key-only"
if [ -d /etc/ssh/sshd_config.d ]; then
    cat > /etc/ssh/sshd_config.d/99-home-buddy.conf <<EOF
Port ${SSH_PORT}
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
    sshd -t && systemctl reload ssh 2>/dev/null || systemctl reload sshd
else
    warn "no /etc/ssh/sshd_config.d — harden sshd by hand"
fi

log "firewall: SSH only"
ufw --force reset >/dev/null
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow "${SSH_PORT}/tcp" >/dev/null
ufw --force enable >/dev/null
ufw status verbose | head -5

log "unattended upgrades"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
systemctl enable --now unattended-upgrades >/dev/null

log "fail2ban: sshd"
cat > /etc/fail2ban/jail.d/sshd.local <<EOF
[sshd]
enabled = true
port = ${SSH_PORT}
maxretry = 5
findtime = 10m
bantime = 1h
EOF
systemctl enable --now fail2ban >/dev/null

log "swap: ${SWAP_SIZE} (insurance against an OOM kill on 1 GB)"
if ! swapon --show | grep -q .; then
    fallocate -l "$SWAP_SIZE" /swapfile
    chmod 600 /swapfile
    mkswap /swapfile >/dev/null
    swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    sysctl -q vm.swappiness=10
    echo 'vm.swappiness=10' > /etc/sysctl.d/99-home-buddy.conf
else
    echo "swap already active: $(swapon --show --noheadings | head -1)"
fi

log "app directory: ${APP_DIR}"
install -d -m 750 -o "$DOMAIN_USER" -g "$DOMAIN_USER" "$APP_DIR"
install -d -m 750 -o "$DOMAIN_USER" -g "$DOMAIN_USER" "$APP_DIR/backups"

log "weekly image prune (10 GB disk)"
cat > /etc/cron.weekly/docker-prune <<'EOF'
#!/bin/sh
docker image prune -af --filter "until=168h" >/dev/null 2>&1 || true
docker builder prune -af --filter "until=168h" >/dev/null 2>&1 || true
EOF
chmod +x /etc/cron.weekly/docker-prune

log "summary"
echo "docker:   $(docker --version)"
echo "compose:  $(docker compose version --short)"
echo "swap:     $(swapon --show --noheadings | awk '{print $3}' | tr '\n' ' ')"
echo "ufw:      $(ufw status | head -1)"
echo "app dir:  ${APP_DIR}"
echo
echo "next: copy docker/compose.prod.yaml + infra/gatus/config.yaml into ${APP_DIR},"
echo "      create ${APP_DIR}/.env (see docs/deploy-vps.md), then:"
echo "      cd ${APP_DIR} && docker compose pull && docker compose up -d"
