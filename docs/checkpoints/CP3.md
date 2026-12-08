# CP3 · Delivery pipeline

| | |
| --- | --- |
| Status | Spec (tag `cp3-spec` once Pushkar replies "frozen") |
| Owner | Harjot. Reviewer: Pushkar |
| Depends on | CP0 (`cp0-done`), placeholder app and `Dockerfile` |

**Goal:** a push to `main` runs every pipeline stage and deploys to kind through Docker Hub and
Ansible, with zero downtime and automatic rollback. It is proven first with Pushkar's placeholder
image and is unchanged when the real app arrives.



### 4.1 Files you create

```
docker-compose.yml                 vault + elk profiles (Pushkar adds the api-dev block only)
jenkins/plugins.txt                plugin list (documentation; install through the UI)
Jenkinsfile                        main pipeline
scripts/ci_venv.sh                 persistent CI virtualenv keyed by the requirements hash
scripts/vault_bootstrap.sh         idempotent Vault setup from .secrets.local
scripts/smoke_test.sh              C11
scripts/probe.sh                   prints HTTP codes every 0.2 s during rollouts
ansible/ansible.cfg, ansible/inventory.ini
ansible/playbooks/bootstrap.yml    roles: docker, kubernetes, monitoring (run by you)
ansible/playbooks/deploy.yml       roles: kubernetes (asserts only), application (run by Jenkins)
ansible/roles/docker/tasks/main.yml
ansible/roles/kubernetes/tasks/main.yml
ansible/roles/application/{tasks/main.yml,templates/*.yaml.j2,defaults/main.yml}
Makefile targets: cluster, up, down
```

### 4.2 Tasks

**H3.1 Jenkins plugins and global config (1 h).** Install these plugins (also listed in
`jenkins/plugins.txt`):
- `git`, `github`, `workflow-aggregator`, `pipeline-stage-view`
- `credentials-binding`, `hashicorp-vault-plugin`
- `junit`, `timestamper`, `ansicolor`, `ws-cleanup`, `pipeline-utility-steps`

Then:
- Set the Jenkins URL to `https://<dev-domain>/`.
- Give the JVM `-Xmx768m`: edit with `sudo systemctl edit jenkins` and add
  `Environment="JAVA_OPTS=-Xmx768m"`.

**H3.2 Vault (2 h)**
- `docker-compose.yml`, service `vault`:
  ```yaml
  services:
    vault:
      profiles: ["vault"]
      image: hashicorp/vault:<the exact tag you pull today; never "latest">
      cap_add: [IPC_LOCK]
      ports: ["8200:8200"]
      environment:
        VAULT_DEV_ROOT_TOKEN_ID: ${VAULT_DEV_ROOT_TOKEN}
        VAULT_DEV_LISTEN_ADDRESS: 0.0.0.0:8200
      command: server -dev
  ```
  Run it with `set -a; . ./.secrets.local; set +a; docker compose --profile vault up -d`.
- `scripts/vault_bootstrap.sh` is idempotent and runs every Vault command through
  `docker compose exec -T -e VAULT_TOKEN=… vault vault …`:
  ```bash
  vault auth enable approle || true
  vault kv put secret/ci/dockerhub username="$DOCKERHUB_USERNAME" token="$DOCKERHUB_TOKEN"
  vault kv put secret/ci/github token="$GITHUB_TOKEN"
  vault kv put secret/app/fraud-api api_key="$API_KEY"
  vault policy write jenkins - <<'EOF'
  path "secret/data/ci/*"  { capabilities = ["read"] }
  path "secret/data/app/*" { capabilities = ["read"] }
  EOF
  vault write auth/approle/role/jenkins token_policies=jenkins token_ttl=1h token_max_ttl=4h secret_id_ttl=0
  vault write auth/approle/role/jenkins/role-id role_id="$JENKINS_ROLE_ID"
  vault write auth/approle/role/jenkins/custom-secret-id secret_id="$JENKINS_SECRET_ID" || true
  ```
  The role ID and secret ID are fixed values from `.secrets.local`. After any Vault restart, rerun
  the script and the Jenkins credential stays valid.
- In Jenkins:
  1. Add a credential of type "Vault App Role Credential" with ID `vault-approle`, role ID and
     secret ID from `.secrets.local`, path `approle`.
  2. Under Manage Jenkins → System → Vault Plugin, set URL `http://127.0.0.1:8200`, credential
     `vault-approle`, KV engine version 2.
- **Check:** a scratch pipeline job using `withVault` prints `****` for the Docker Hub token.

**H3.3 Webhook and jobs (0.5 h)**
- Start ngrok in a `tmux` window named `ngrok` (`tmux new -s ngrok`):
  `ngrok http 8080 --url https://<dev-domain>`.
- In the GitHub repo, go to Settings → Webhooks and add:
  - Payload URL `https://<dev-domain>/github-webhook/` (the trailing slash is required)
  - Content type `application/json`
  - "Just the push event"
- Create the Jenkins job `fraud-api`: type Pipeline, "Pipeline script from SCM", Git, repo URL
  exactly as on GitHub (`https://github.com/<owner>/fraud-mlops.git`), branch `*/main`, script
  path `Jenkinsfile`. Tick "GitHub hook trigger for GITScm polling".

**H3.4 `scripts/ci_venv.sh` (0.5 h)**
```bash
#!/usr/bin/env bash
# Prints the path of a virtualenv matching the current requirements files; builds it once.
set -euo pipefail
root="${VENV_ROOT:-/var/lib/jenkins/venvs}"
hash=$(cat requirements*.txt 2>/dev/null | sha256sum | cut -c1-12)
venv="$root/fraud-$hash"
if [ ! -x "$venv/bin/python" ]; then
  mkdir -p "$root"
  python3 -m venv "$venv" >&2
  "$venv/bin/pip" install -q --upgrade pip >&2
  for f in requirements.txt requirements-ml.txt requirements-dev.txt; do
    [ -f "$f" ] && "$venv/bin/pip" install -q -r "$f" >&2
  done
fi
echo "$venv"
```

**H3.5 kind cluster for Jenkins (0.5 h).** Add a `make cluster` target that creates the cluster
if it is missing and exports the kubeconfig for Jenkins:
```bash
kind get clusters | grep -qx fraud || kind create cluster --config kubernetes/kind-config.yaml
sudo mkdir -p /var/lib/jenkins/.kube
kind export kubeconfig --name fraud --kubeconfig /tmp/jenkins-kubeconfig
sudo install -o jenkins -g jenkins -m 600 /tmp/jenkins-kubeconfig /var/lib/jenkins/.kube/config
sudo -u jenkins kubectl get nodes
```

**H3.6 Ansible roles (3 h)**
- `ansible.cfg`: `inventory = inventory.ini`, `roles_path = roles`, `stdout_callback = yaml`.
- `inventory.ini`: `localhost ansible_connection=local ansible_python_interpreter=/usr/bin/python3`.
- **Role `docker`:** assert `docker info` works and Docker Hub is reachable (an `uri` call to
  `https://hub.docker.com`).
- **Role `kubernetes`:**
  - assert the kind cluster `fraud` exists;
  - ensure namespace `fraud`;
  - apply metrics-server from `kubernetes/metrics-server/components.yaml` (CP4; skip the task
    with `when: false` until then).
- **Role `application`** (`kubernetes.core.k8s`, `apply: true`; `defaults`: `image_repo`,
  `image_tag`, `repo_root: "{{ playbook_dir }}/../.."`):
  1. Discover the kind gateway (decision D6):
     ```yaml
     - name: Read kind network
       command: docker network inspect kind
       register: kind_net
       changed_when: false
     - name: IPv4 gateway of the kind network
       set_fact:
         kind_gateway: "{{ (kind_net.stdout | from_json)[0].IPAM.Config | map(attribute='Gateway') | select('match', '^[0-9.]+$') | first }}"
     ```
  2. ConfigMap `fraud-config`: `LOGSTASH_HOST={{ kind_gateway }}`, `LOGSTASH_PORT=5000`,
     `POLICY_PATH=/etc/fraud/policy.yaml`, `LOG_LEVEL=INFO`, `POLICY_POLL_SECONDS=5`.
  3. ConfigMap `fraud-policy` with key `policy.yaml` from
     `lookup('file', repo_root + '/policy/policy.yaml')`. **Tag this task `policy`.**
  4. Secret `fraud-api-secret`, `stringData: {API_KEY: "{{ lookup('env','API_KEY') }}"}`,
     with `no_log: true`.
  5. Deployment from the template below.
  6. Service `fraud-api`, type NodePort, port 8000 → targetPort 8000, nodePort 30080.
  7. HPA (in CP4; tasks guarded with `when: enable_hpa | default(false)` until then).
  8. Wait: `kubectl -n fraud rollout status deployment/fraud-api --timeout=180s`,
     `changed_when: false`.
- **Deployment template** (`templates/deployment.yaml.j2`). It has no `replicas` field; the HPA
  owns replicas.
  ```yaml
  apiVersion: apps/v1
  kind: Deployment
  metadata: {name: fraud-api, namespace: fraud, labels: {app: fraud-api}}
  spec:
    revisionHistoryLimit: 5
    selector: {matchLabels: {app: fraud-api}}
    strategy: {type: RollingUpdate, rollingUpdate: {maxSurge: 1, maxUnavailable: 0}}
    template:
      metadata:
        labels: {app: fraud-api}
        annotations: {checksum/secret: "{{ lookup('env','API_KEY') | hash('sha256') }}"}
      spec:
        containers:
          - name: api
            image: "{{ image_repo }}:{{ image_tag }}"
            imagePullPolicy: IfNotPresent
            ports: [{containerPort: 8000}]
            envFrom: [{configMapRef: {name: fraud-config}}, {secretRef: {name: fraud-api-secret}}]
            env:
              - {name: BUILD_TAG, value: "{{ image_tag }}"}
              - name: POD_NAME
                valueFrom: {fieldRef: {fieldPath: metadata.name}}
            volumeMounts: [{name: policy, mountPath: /etc/fraud, readOnly: true}]
            resources: {requests: {cpu: 200m, memory: 256Mi}, limits: {cpu: 500m, memory: 512Mi}}
            readinessProbe: {httpGet: {path: /ready, port: 8000}, periodSeconds: 3, failureThreshold: 2}
            livenessProbe: {httpGet: {path: /health, port: 8000}, initialDelaySeconds: 15, periodSeconds: 10}
        volumes: [{name: policy, configMap: {name: fraud-policy}}]
  ```
  The volume mounts the whole directory (no `subPath`), so policy updates reach running pods.
- **Check:** `API_KEY=x ansible-playbook playbooks/deploy.yml -e image_repo=<user>/fraud-api -e image_tag=<tag>`
  run twice; the second run reports `changed=0`.

**H3.7 `Jenkinsfile` (2 h)**
```groovy
def vaultCfg = [vaultUrl: 'http://127.0.0.1:8200', vaultCredentialId: 'vault-approle', engineVersion: 2]
def apiKey   = [[path: 'secret/app/fraud-api', secretValues: [[envVar: 'API_KEY', vaultKey: 'api_key']]]]

pipeline {
  agent any
  triggers { githubPush(); pollSCM('H/5 * * * *') }
  options { disableConcurrentBuilds(); timestamps(); ansiColor('xterm'); timeout(time: 30, unit: 'MINUTES') }
  environment {
    DOCKERHUB_USER = '<dockerhub-username>'          // not a secret
    IMAGE_REPO     = "${DOCKERHUB_USER}/fraud-api"
    FRAUD_DATA_DIR = '/srv/fraud-data'
    KUBECONFIG     = '/var/lib/jenkins/.kube/config'
    SMOKE_SCORE    = '0'                              // set to '1' at I1
  }
  stages {
    stage('Checkout') {
      steps {
        checkout scm
        script {
          env.GIT_SHA7  = sh(returnStdout: true, script: 'git rev-parse --short=7 HEAD').trim()
          env.IMAGE_TAG = "${env.BUILD_NUMBER}-${env.GIT_SHA7}"
          env.VENV      = sh(returnStdout: true, script: 'scripts/ci_venv.sh').trim()
        }
        sh 'mkdir -p reports'
      }
    }
    stage('Lint')        { steps { sh '$VENV/bin/ruff check .' } }
    stage('Secret scan') { steps { sh 'gitleaks dir . --redact --exit-code 1 --report-path reports/gitleaks.json' } }
    stage('Tests')       { steps { sh '$VENV/bin/pytest tests --ignore=tests/consistency --junitxml=reports/tests.xml' } }
    stage('Consistency') {
      when { expression { fileExists('ml/models/current.txt') } }
      steps { sh '$VENV/bin/pytest tests/consistency --junitxml=reports/consistency.xml' }
    }
    stage('Model gate') {
      when { expression { fileExists('ml/models/current.txt') } }
      steps { sh '$VENV/bin/python -m ml.gate --models-dir ml/models --data-dir $FRAUD_DATA_DIR --junit reports/model-gate.xml --json reports/model-gate.json' }
    }
    stage('Build image') { steps { sh 'docker build --build-arg BUILD_TAG=$IMAGE_TAG -t $IMAGE_REPO:$IMAGE_TAG .' } }
    stage('Trivy') {
      steps {
        sh '''set +e
          trivy image --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 \
            --cache-dir /var/lib/jenkins/.cache/trivy --output reports/trivy.txt $IMAGE_REPO:$IMAGE_TAG
          rc=$?; cat reports/trivy.txt; exit $rc'''
      }
    }
    stage('Push') {
      steps {
        withVault(configuration: vaultCfg, vaultSecrets: [[path: 'secret/ci/dockerhub', secretValues: [
            [envVar: 'DH_USER', vaultKey: 'username'], [envVar: 'DH_TOKEN', vaultKey: 'token']]]]) {
          sh 'echo "$DH_TOKEN" | docker login -u "$DH_USER" --password-stdin && docker push $IMAGE_REPO:$IMAGE_TAG'
        }
      }
    }
    stage('Deploy') {
      steps {
        withVault(configuration: vaultCfg, vaultSecrets: apiKey) {
          sh 'cd ansible && ansible-playbook playbooks/deploy.yml -e image_repo=$IMAGE_REPO -e image_tag=$IMAGE_TAG'
        }
      }
    }
    stage('Smoke test') {
      steps {
        withVault(configuration: vaultCfg, vaultSecrets: apiKey) {
          script {
            if (sh(returnStatus: true, script: 'scripts/smoke_test.sh $IMAGE_TAG') != 0) {
              sh 'kubectl -n fraud rollout undo deployment/fraud-api && kubectl -n fraud rollout status deployment/fraud-api --timeout=180s'
              error('Smoke test failed; rolled back to the previous revision')
            }
          }
        }
      }
    }
  }
  post {
    always {
      junit allowEmptyResults: true, testResults: 'reports/*.xml'
      archiveArtifacts artifacts: 'reports/**', allowEmptyArchive: true
      cleanWs()
    }
  }
}
```

**H3.8 Smoke test, probe and rollback (1 h)**
- `scripts/smoke_test.sh <expected_tag>`:
  1. `kubectl -n fraud rollout status deployment/fraud-api --timeout=180s`.
  2. Poll `http://localhost:8000/ready` for up to 60 s until `status == ready` and
     `build_tag == <expected_tag>` (parse with `python3 -c 'import json,sys;…'`).
  3. If `SMOKE_SCORE=1`, POST a fixture request from `tests/fixtures/consistency_rows.csv` (first
     row, `is_fraud` dropped) to `/v1/score` with `X-API-Key: $API_KEY`, and require HTTP 200 and a
     `decision` field.
  4. Exit 0 if all checks pass, otherwise 1, printing which check failed.
- `scripts/probe.sh`: every 0.2 s, `curl -s -o /dev/null -w '%{http_code}' localhost:8000/health`.
  It prints a running count of each status code; stop it with Ctrl-C.
- **Rollback test:** push a branch commit whose `Dockerfile` CMD points to a missing module. The
  smoke test fails, the previous revision returns, and `kubectl rollout history` shows it.

**H3.9 gitleaks and Trivy (1 h)**
- Install both as binaries in `/usr/local/bin`, using each project's latest GitHub release
  (`gitleaks` v8.x; `trivy` from Aqua's apt repository or its release tarball). Record the versions
  in `jenkins/plugins.txt`.
- Warm the Trivy cache as `jenkins`:
  `sudo -u jenkins trivy image --download-db-only --cache-dir /var/lib/jenkins/.cache/trivy`.
- **Negative tests** on a throwaway branch (never merged):
  - a fake AWS-style key in a file → the "Secret scan" stage fails;
  - `FROM python:3.8-slim` in a copy of the Dockerfile → the "Trivy" stage fails.
  - Record both build URLs in `docs/checkpoints/CP3.md`.

### 4.3 CP3 acceptance

- [ ] A push to `main` starts `fraud-api` with no clicks (the GitHub delivery shows 200; the build
      cause is a GitHub push).
- [ ] Every stage is green with the placeholder app; Docker Hub shows `<build>-<sha7>`.
- [ ] `curl localhost:8000/` shows the new build tag after the push.
- [ ] During a rollout, `scripts/probe.sh` shows only 200s.
- [ ] The broken commit is rolled back automatically.
- [ ] The gitleaks and Trivy negative tests fail at the right stage.
- [ ] Jenkins stores no credential except `vault-approle`; the console shows `****`;
      `git grep -i token` finds nothing secret.
- [ ] A second `deploy.yml` run reports `changed=0`.
- [ ] Tag `cp3-done`.

**Simplifications if you hit the 150% time box:** run Trivy with `--exit-code 0` for one day
(report only), then fix; replace `ansicolor` and `timestamper` with plain output.

## Change log

- 8 Dec 2026: spec written (Vault image pinned to `hashicorp/vault:2.2.2`, gitleaks v8.30.1, trivy v0.77.0).
