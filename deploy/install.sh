#!/usr/bin/env bash
# One-command installer for a fresh Ubuntu server (e.g. Oracle Cloud Always Free).
#   curl -fsSL https://raw.githubusercontent.com/Jaspal-glitchJs/AI-Company/main/deploy/install.sh | bash
# Re-run it any time to update to the latest code from GitHub.
set -euo pipefail
REPO="${REPO:-https://github.com/Jaspal-glitchJs/AI-Company.git}"
DIR="$HOME/AI-Company"

echo "==> Installing Docker (if needed)"
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER" || true
fi
DOCKER="docker"; docker info >/dev/null 2>&1 || DOCKER="sudo docker"

echo "==> Opening web ports 80 and 443 in the server firewall"
if command -v iptables >/dev/null 2>&1; then
  for p in 80 443; do
    sudo iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || sudo iptables -I INPUT -p tcp --dport $p -j ACCEPT
  done
  if command -v netfilter-persistent >/dev/null 2>&1; then sudo netfilter-persistent save || true; fi
fi

echo "==> Getting the latest code"
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull --ff-only; else git clone "$REPO" "$DIR"; fi
cd "$DIR"
mkdir -p data

if [ ! -f .env ]; then
  echo "==> First-time setup"
  IP="$(curl -fsSL https://api.ipify.org || curl -fsSL https://ifconfig.me)"
  SITE="${IP//./-}.sslip.io"
  read -rp "Your web address will be https://$SITE  (press Enter to accept, or type your own domain): " CUSTOM </dev/tty
  SITE="${CUSTOM:-$SITE}"
  read -rp "Anthropic API key (sk-ant-..., or press Enter to skip for the free \$0 setup): " KEY </dev/tty
  read -rp "Owner username [owner]: " USERNAME </dev/tty
  while true; do
    read -rsp "Owner password (min 10 characters): " PW </dev/tty; echo
    [ "${#PW}" -ge 10 ] && break; echo "Too short, try again."
  done
  umask 077
  cat > .env <<ENV
ANTHROPIC_API_KEY=$KEY
OWNER_USERNAME=${USERNAME:-owner}
OWNER_PASSWORD=$PW
SECRET_KEY=$(head -c 32 /dev/urandom | base64 | tr -d '\n/+=')
SITE_ADDRESS=$SITE
ENV
fi

echo "==> Building and starting (first time takes a few minutes)"
$DOCKER compose -f deploy/docker-compose.yml up -d --build
SITE="$(grep ^SITE_ADDRESS .env | cut -d= -f2)"
echo
echo "Done. Open: https://$SITE   (the HTTPS certificate can take a minute on first start)"
echo "Logs:  cd $DIR && $DOCKER compose -f deploy/docker-compose.yml logs -f app"
