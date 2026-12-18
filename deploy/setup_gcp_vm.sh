#!/usr/bin/env bash
# Provisioning idempotent de Clodo PT sur Google Cloud Free Tier (e2-micro, 1 Go RAM)
# OS supportés : Debian 12 / Ubuntu 24.04 LTS minimal
#
# Usage (depuis le dossier cloné de Clodo PT sur la VM) :
#   chmod +x deploy/setup_gcp_vm.sh
#   ./deploy/setup_gcp_vm.sh

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER="${SUDO_USER:-$USER}"
APP_HOME="$(eval echo "~${APP_USER}")"

echo "==> [1/6] Configuration du fichier Swap 2 Go (/swapfile)..."
if [ ! -f /swapfile ]; then
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  if ! grep -q '^/swapfile ' /etc/fstab; then
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
  fi
  echo 'vm.swappiness=20' | sudo tee /etc/sysctl.d/99-clodo-swap.conf >/dev/null
  sudo sysctl -p /etc/sysctl.d/99-clodo-swap.conf >/dev/null
  echo "    Swap 2 Go activé et persisté."
else
  echo "    /swapfile existe déjà — étape ignorée."
fi
free -h

echo "==> [2/6] Installation des dépendances système minimales..."
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends \
  git python3 python3-venv python3-pip curl ca-certificates sqlite3

echo "==> [3/6] Installation des CLI officiels (agy + claude)..."
if ! command -v agy >/dev/null 2>&1 && [ ! -x "${APP_HOME}/.local/bin/agy" ]; then
  echo "    Installation d'Antigravity CLI (agy)..."
  curl -fsSL https://antigravity.google/cli/install.sh | bash
else
  echo "    agy déjà installé."
fi

if ! command -v claude >/dev/null 2>&1 && [ ! -x "${APP_HOME}/.local/bin/claude" ]; then
  echo "    Installation de Claude Code CLI (claude)..."
  curl -fsSL https://claude.ai/install.sh | bash
else
  echo "    claude déjà installé."
fi

echo "==> [4/6] Environnement Python (.venv) & dépendances FastAPI..."
cd "${APP_DIR}"
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/python -m pip install -r requirements.txt -q

echo "==> [5/6] Installation du service systemd (clodo-pt.service)..."
TMP_UNIT="$(mktemp)"
sed \
  -e "s|__CLODO_USER__|${APP_USER}|g" \
  -e "s|__CLODO_DIR__|${APP_DIR}|g" \
  -e "s|__CLODO_HOME__|${APP_HOME}|g" \
  "${APP_DIR}/deploy/clodo-pt.service" > "${TMP_UNIT}"

sudo mv "${TMP_UNIT}" /etc/systemd/system/clodo-pt.service
sudo chmod 644 /etc/systemd/system/clodo-pt.service
sudo systemctl daemon-reload
sudo systemctl enable --now clodo-pt.service
sudo systemctl status clodo-pt.service --no-pager || true

echo "==> [6/6] Installation de Tailscale (accès HTTPS privé sans port public)..."
if ! command -v tailscale >/dev/null 2>&1; then
  curl -fsSL https://tailscale.com/install.sh | sh
else
  echo "    Tailscale déjà installé."
fi

cat <<'EOF'

========================================================================
 Installation terminée ! Étapes manuelles uniques restantes en SSH :
========================================================================
 1. Authentifier agy (Google AI Pro) :
      agy
    (puis quitter avec /exit une fois connecté)

 2. Authentifier claude (Claude Pro) :
      claude
    (puis quitter avec /exit une fois connecté)

 3. Connecter Tailscale et activer HTTPS privé (PWA mobile) :
      sudo tailscale up
      sudo tailscale serve --bg 8000

 4. Vérifier le service :
      curl -s http://127.0.0.1:8000/health
      tailscale serve status
========================================================================
EOF
