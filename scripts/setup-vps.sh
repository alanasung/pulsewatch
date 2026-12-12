#!/usr/bin/env bash
# One-time setup for a fresh Ubuntu VPS. Run as root:
#   curl -fsSL <raw url of this file> | bash -s -- <your-github-repo-url>
# Installs Docker, opens only SSH/HTTP/HTTPS, creates a deploy user, clones the repo.

set -euo pipefail

REPO_URL="${1:?usage: setup-vps.sh <git repo url>}"
DEPLOY_USER=deploy

apt-get update
apt-get install -y ca-certificates curl git ufw

# Docker from Docker's own install script (includes the compose plugin).
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi

# Firewall: deny everything incoming except SSH, HTTP and HTTPS.
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable

# A non-root user that can run docker, for GitHub Actions to SSH in as.
if ! id "$DEPLOY_USER" >/dev/null 2>&1; then
  adduser --disabled-password --gecos "" "$DEPLOY_USER"
  usermod -aG docker "$DEPLOY_USER"
  mkdir -p /home/$DEPLOY_USER/.ssh
  chmod 700 /home/$DEPLOY_USER/.ssh
  touch /home/$DEPLOY_USER/.ssh/authorized_keys
  chmod 600 /home/$DEPLOY_USER/.ssh/authorized_keys
  chown -R $DEPLOY_USER:$DEPLOY_USER /home/$DEPLOY_USER/.ssh
fi

sudo -u "$DEPLOY_USER" git clone "$REPO_URL" "/home/$DEPLOY_USER/pulsewatch" || true

cat <<MSG

Done. Next:
  1. Add the deploy public key to /home/$DEPLOY_USER/.ssh/authorized_keys
  2. As $DEPLOY_USER: cd ~/pulsewatch && cp .env.example .env && edit .env
  3. Put your domain in deploy/nginx/prod/pulsewatch.conf
  4. docker compose -f docker-compose.prod.yml up -d --build
MSG
