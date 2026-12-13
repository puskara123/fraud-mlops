// fraud-api delivery pipeline (CP3). Triggered by the GitHub webhook on every push to main.
// Secrets come only from Vault (AppRole credential `vault-approle`); none are stored in Jenkins.
def vaultCfg = [vaultUrl: 'http://127.0.0.1:8200', vaultCredentialId: 'vault-approle', engineVersion: 2]
def apiKey   = [[path: 'secret/app/fraud-api', secretValues: [[envVar: 'API_KEY', vaultKey: 'api_key']]]]

pipeline {
  agent any
  triggers { githubPush(); pollSCM('H/5 * * * *') }
  options {
    disableConcurrentBuilds()
    timestamps()
    ansiColor('xterm')
    timeout(time: 30, unit: 'MINUTES')
  }
  environment {
    DOCKERHUB_USER = 'harjotsingh12312'                // Docker Hub username (not a secret)
    IMAGE_REPO     = "${DOCKERHUB_USER}/fraud-api"
    FRAUD_DATA_DIR = '/srv/fraud-data'
    KUBECONFIG     = '/var/lib/jenkins/.kube/config'
    KUBE_CONTEXT   = 'kind-fraud'
    SMOKE_SCORE    = '1'                               // real API merged (I1): smoke also scores a transaction
  }
  stages {
    stage('Checkout') {
      steps {
        checkout scm
        script {
          env.GIT_SHA7  = sh(returnStdout: true, script: 'git rev-parse --short=7 HEAD').trim()
          env.IMAGE_TAG = "${env.BUILD_NUMBER}-${env.GIT_SHA7}"
          env.VENV      = sh(returnStdout: true, script: 'scripts/ci_venv.sh').trim()
          currentBuild.displayName = "#${env.BUILD_NUMBER} ${env.GIT_SHA7}"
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
      steps {
        sh '$VENV/bin/python -m ml.gate --models-dir ml/models --data-dir $FRAUD_DATA_DIR --junit reports/model-gate.xml --json reports/model-gate.json'
      }
    }
    stage('Build image') {
      steps { sh 'docker build --pull --build-arg BUILD_TAG=$IMAGE_TAG --build-arg APT_REFRESH=$(date +%F) -t $IMAGE_REPO:$IMAGE_TAG .' }
    }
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
              sh '''kubectl --context $KUBE_CONTEXT -n fraud rollout undo deployment/fraud-api
                    kubectl --context $KUBE_CONTEXT -n fraud rollout status deployment/fraud-api --timeout=180s
                    kubectl --context $KUBE_CONTEXT -n fraud rollout history deployment/fraud-api'''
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
      sh 'docker image rm $IMAGE_REPO:$IMAGE_TAG >/dev/null 2>&1 || true'
      cleanWs()
    }
  }
}
