#!/usr/bin/env bash
# Idempotent Jenkins setup on the demo laptop: plugins, no setup wizard, admin user, Vault plugin
# + AppRole credential, and the fraud-api job, all from jenkins/casc.yaml (Configuration as Code).
# Needs sudo. Reads JENKINS_ROLE_ID / JENKINS_SECRET_ID from .secrets.local.
# The admin password is generated once and kept in ~/.jenkins-admin-password (mode 600).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PM_VERSION=2.17.0
JH=/var/lib/jenkins

set -a; . ./.secrets.local; set +a
: "${JENKINS_ROLE_ID:?missing in .secrets.local}" "${JENKINS_SECRET_ID:?missing in .secrets.local}"

pwfile="$HOME/.jenkins-admin-password"
[ -s "$pwfile" ] || (umask 077; openssl rand -base64 18 | tr -d '/+=' > "$pwfile")

echo "==> plugins"
pm=/opt/jenkins-plugin-manager-$PM_VERSION.jar
[ -f "$pm" ] || sudo curl -fsSL -o "$pm" \
  "https://github.com/jenkinsci/plugin-installation-manager-tool/releases/download/$PM_VERSION/jenkins-plugin-manager-$PM_VERSION.jar"
sudo -u jenkins java -jar "$pm" --war /usr/share/java/jenkins.war \
  --plugin-download-directory "$JH/plugins" --plugin-file jenkins/plugins.txt --verbose 2>&1 \
  | grep -E 'Done|Downloaded|already installed|rror' | tail -5 || true

echo "==> Configuration as Code"
sudo install -o jenkins -g jenkins -m 644 jenkins/casc.yaml "$JH/casc.yaml"
sudo mkdir -p /etc/jenkins
printf 'JENKINS_ADMIN_PASSWORD=%s\nJENKINS_ROLE_ID=%s\nJENKINS_SECRET_ID=%s\n' \
  "$(cat "$pwfile")" "$JENKINS_ROLE_ID" "$JENKINS_SECRET_ID" \
  | sudo install -o root -g jenkins -m 640 /dev/stdin /etc/jenkins/fraud-casc.env
sudo mkdir -p /etc/systemd/system/jenkins.service.d
sudo tee /etc/systemd/system/jenkins.service.d/override.conf >/dev/null <<EOF
[Service]
Environment="JAVA_OPTS=-Xmx768m -Djenkins.install.runSetupWizard=false"
Environment="CASC_JENKINS_CONFIG=$JH/casc.yaml"
EnvironmentFile=/etc/jenkins/fraud-casc.env
EOF
sudo systemctl daemon-reload
sudo systemctl restart jenkins

echo "==> waiting for Jenkins"
for _ in $(seq 1 90); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -u "admin:$(cat "$pwfile")" http://localhost:8080/api/json || true)
  [ "$code" = 200 ] && break; sleep 2
done
[ "$code" = 200 ] || { echo "Jenkins not up (HTTP $code); see: sudo journalctl -u jenkins -n 80"; exit 1; }
curl -sf -u "admin:$(cat "$pwfile")" http://localhost:8080/job/fraud-api/api/json >/dev/null \
  && echo "job fraud-api: present" || { echo "job fraud-api missing"; exit 1; }
echo "Jenkins ready at http://localhost:8080  (user admin, password in $pwfile)"
