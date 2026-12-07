#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu VM (Oracle Cloud Always Free, x86 or ARM), then start the stack.
#   bash deploy/setup_vm.sh            (run from the repository folder on the VM)
set -euo pipefail

if ! command -v docker >/dev/null; then
  echo ">> installing Docker"
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi

# Small VMs: add swap so builds and the JVM (ZooKeeper) never run out of memory.
if ! swapon --show | grep -q /swapfile; then
  echo ">> adding 2G swap"
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
  sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

# Oracle's Ubuntu images block inbound ports with iptables even when the cloud firewall allows them.
echo ">> opening ports 80 and 443 in the VM firewall"
for port in 80 443; do
  sudo iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null \
    || sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport "$port" -j ACCEPT
done
sudo apt-get install -y -qq iptables-persistent >/dev/null 2>&1 || true
sudo netfilter-persistent save >/dev/null 2>&1 || true

if [ ! -f .env ]; then
  ip=$(curl -fsS https://api.ipify.org)
  echo ">> writing .env for http://$ip"
  cat > .env <<EOF
BASE_URL=http://$ip
HTTP_PORT=80
POSTGRES_PASSWORD=$(openssl rand -hex 16)
EOF
fi

echo ">> starting the stack"
sudo docker compose up -d --build
sudo docker compose ps
