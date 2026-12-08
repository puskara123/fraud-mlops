#!/usr/bin/env bash
# Checks that this machine can run the fraud platform. Exit code 1 if any check FAILs.
# WARN items are needed by a later checkpoint (named in the message) but do not block CP0.
# Usage: scripts/doctor.sh
set -u

KIND_VERSION="v0.33.0"
PY_VERSION="3.12"
MIN_MEM_GIB=8
WANT_MEM_GIB=11
MIN_DISK_GIB=20

fails=0
warns=0
pass() { printf '  \033[32mPASS\033[0m %s\n' "$1"; }
warn() { printf '  \033[33mWARN\033[0m %s\n' "$1"; warns=$((warns + 1)); }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$1"; fails=$((fails + 1)); }
have() { command -v "$1" >/dev/null 2>&1; }

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "Host"
if grep -qi microsoft /proc/version 2>/dev/null; then pass "running inside WSL"; else warn "not WSL (fine on native Linux)"; fi
if [ "$(ps -p 1 -o comm= 2>/dev/null)" = "systemd" ]; then pass "systemd is PID 1"; else fail "systemd not enabled: add [boot] systemd=true to /etc/wsl.conf, then wsl --shutdown"; fi
if [ "$(stat -fc %T /sys/fs/cgroup 2>/dev/null)" = "cgroup2fs" ]; then pass "cgroup v2"; else fail "cgroup v2 required (Kubernetes 1.35+ node images dropped cgroup v1)"; fi
case "$repo_dir" in
  /mnt/*) fail "repo is on the Windows filesystem ($repo_dir); clone it under ~ instead" ;;
  *) pass "repo on the Linux filesystem ($repo_dir)" ;;
esac
mem_gib=$(awk '/MemTotal/ {printf "%d", $2 / 1048576}' /proc/meminfo)
if [ "$mem_gib" -lt "$MIN_MEM_GIB" ]; then fail "memory ${mem_gib} GiB (< ${MIN_MEM_GIB}); raise memory= in .wslconfig"
elif [ "$mem_gib" -lt "$WANT_MEM_GIB" ]; then warn "memory ${mem_gib} GiB; 12 GB in .wslconfig is recommended"
else pass "memory ${mem_gib} GiB"; fi
disk_gib=$(df -BG --output=avail "$repo_dir" | tail -1 | tr -dc '0-9')
if [ "$disk_gib" -lt "$MIN_DISK_GIB" ]; then warn "free disk ${disk_gib} GiB (< ${MIN_DISK_GIB})"; else pass "free disk ${disk_gib} GiB"; fi

echo "Git"
if have git; then pass "git $(git --version | awk '{print $3}')"; else fail "git missing"; fi
if [ -n "$(git config user.name)" ] && [ -n "$(git config user.email)" ]; then
  pass "git identity: $(git config user.name) <$(git config user.email)>"
else
  fail "git user.name / user.email not set"
fi

echo "Docker"
if have docker; then
  if docker info >/dev/null 2>&1; then
    os=$(docker info --format '{{.OperatingSystem}}')
    case "$os" in
      *"Docker Desktop"*) fail "docker is Docker Desktop ($os); use Docker Engine inside WSL" ;;
      *) pass "Docker Engine: $os, server $(docker info --format '{{.ServerVersion}}')" ;;
    esac
  else
    fail "docker daemon unreachable without sudo: sudo usermod -aG docker \$USER, then open a new shell"
  fi
  if docker compose version >/dev/null 2>&1; then pass "docker compose plugin"; else fail "docker compose plugin missing"; fi
else
  fail "docker CLI missing"
fi

echo "Kubernetes"
if have kind; then
  kv=$(kind version | awk '{print $2}')
  if [ "$kv" = "$KIND_VERSION" ]; then pass "kind $kv"; else warn "kind $kv; the plan pins $KIND_VERSION"; fi
else
  fail "kind missing"
fi
if have kubectl; then pass "kubectl $(kubectl version --client -o json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["clientVersion"]["gitVersion"])' 2>/dev/null)"; else fail "kubectl missing"; fi

echo "Python"
if have python3 && python3 -c "import sys; sys.exit(0 if sys.version.startswith('$PY_VERSION') else 1)"; then
  pass "python $(python3 -c 'import platform; print(platform.python_version())')"
else
  fail "python $PY_VERSION required as python3"
fi
if python3 -c "import venv, ensurepip" >/dev/null 2>&1; then pass "venv and ensurepip available"; else fail "python3-venv missing: sudo apt install python3-venv"; fi

echo "Configuration management"
if have ansible; then pass "ansible $(ansible --version | head -1 | sed 's/.*core //; s/]//')"; else fail "ansible missing: sudo apt install ansible"; fi
if have ansible-galaxy && ansible-galaxy collection list kubernetes.core 2>/dev/null | grep -q kubernetes.core; then
  pass "ansible collection kubernetes.core"
else
  warn "kubernetes.core collection missing (needed in CP3): ansible-galaxy collection install kubernetes.core"
fi
if python3 -c "import kubernetes" >/dev/null 2>&1; then pass "python kubernetes client (system)"; else warn "python3-kubernetes missing (needed in CP3): sudo apt install python3-kubernetes"; fi

echo "Jenkins"
if systemctl is-active --quiet jenkins 2>/dev/null; then pass "jenkins service active"; else fail "jenkins not active: sudo systemctl enable --now jenkins"; fi
if id jenkins >/dev/null 2>&1 && id -nG jenkins | grep -qw docker; then pass "jenkins user in docker group"; else warn "jenkins not in docker group (needed in CP3): sudo usermod -aG docker jenkins && sudo systemctl restart jenkins"; fi

echo "Ports"
for port in 8000 8001 8200 9200 5000 5601; do
  if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${port}\$"; then warn "port $port already in use (needed later)"; else pass "port $port free"; fi
done

echo "Later checkpoints (warnings only)"
for tool in trivy gitleaks ngrok; do
  if have "$tool"; then pass "$tool installed"; else warn "$tool not installed yet (needed in CP3)"; fi
done
if [ -f "$repo_dir/data/paysim.csv" ]; then pass "PaySim data present"; else warn "data/paysim.csv not present yet (needed in CP1)"; fi

echo
echo "Summary: $fails failed, $warns warnings"
[ "$fails" -eq 0 ]
