#!/usr/bin/env bash
# Idempotent Vault setup for the demo laptop (dev-mode Vault from docker-compose.yml).
# Reads secrets from .secrets.local (git-ignored) and writes them to Vault, then sets up
# the AppRole that Jenkins uses. Rerun after every Vault restart: dev mode keeps no state,
# and the fixed role ID / secret ID make the Jenkins credential valid again.
#
# Secrets are passed to the container as environment variables (docker compose exec -e NAME),
# never as command-line values, so they do not show up in `ps` or shell history.
# Usage: scripts/vault_bootstrap.sh            (SECRETS_FILE overrides the secrets path)
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
secrets_file="${SECRETS_FILE:-.secrets.local}"
[ -f "$secrets_file" ] || { echo "missing $secrets_file (see docs/checkpoints/CP3.md)"; exit 1; }
set -a; . "$secrets_file"; set +a

required=(DOCKERHUB_USERNAME DOCKERHUB_TOKEN GITHUB_TOKEN VAULT_DEV_ROOT_TOKEN
          JENKINS_ROLE_ID JENKINS_SECRET_ID API_KEY)
for v in "${required[@]}"; do
  [ -n "${!v:-}" ] || { echo "$v is empty in $secrets_file"; exit 1; }
done
export VAULT_TOKEN="$VAULT_DEV_ROOT_TOKEN"

docker compose --profile vault up -d vault >/dev/null

echo "waiting for Vault"
for _ in $(seq 1 30); do
  docker compose exec -T -e VAULT_TOKEN vault vault status </dev/null >/dev/null 2>&1 && break
  sleep 1
done
docker compose exec -T -e VAULT_TOKEN vault vault status </dev/null >/dev/null

# Runs a shell snippet inside the Vault container with the named variables passed through.
vsh() {
  local script="$1"; shift
  local envs=(-e VAULT_TOKEN)
  for v in "$@"; do envs+=(-e "$v"); done
  docker compose exec -T "${envs[@]}" vault sh -ec "$script" </dev/null
}

vsh 'vault auth list | grep -q "^approle/" || vault auth enable approle'
vsh 'vault kv put secret/ci/dockerhub username="$DOCKERHUB_USERNAME" token="$DOCKERHUB_TOKEN" >/dev/null' \
  DOCKERHUB_USERNAME DOCKERHUB_TOKEN
vsh 'vault kv put secret/ci/github token="$GITHUB_TOKEN" >/dev/null' GITHUB_TOKEN
vsh 'vault kv put secret/app/fraud-api api_key="$API_KEY" >/dev/null' API_KEY

vsh 'vault policy write jenkins - >/dev/null <<EOF
path "secret/data/ci/*"  { capabilities = ["read"] }
path "secret/data/app/*" { capabilities = ["read"] }
EOF'
vsh 'vault write auth/approle/role/jenkins token_policies=jenkins token_ttl=1h token_max_ttl=4h secret_id_ttl=0 >/dev/null'
vsh 'vault write auth/approle/role/jenkins/role-id role_id="$JENKINS_ROLE_ID" >/dev/null' JENKINS_ROLE_ID
# Fails harmlessly if this secret ID already exists.
vsh 'vault write auth/approle/role/jenkins/custom-secret-id secret_id="$JENKINS_SECRET_ID" >/dev/null 2>&1 || true' \
  JENKINS_SECRET_ID

# Check: an AppRole login with the fixed IDs can read the Docker Hub path.
vsh 'export VAULT_TOKEN=$(vault write -field=token auth/approle/login role_id="$JENKINS_ROLE_ID" secret_id="$JENKINS_SECRET_ID");
     vault kv get -field=username secret/ci/dockerhub >/dev/null' JENKINS_ROLE_ID JENKINS_SECRET_ID
echo "Vault bootstrap OK: secrets written, AppRole 'jenkins' can read secret/ci and secret/app"
