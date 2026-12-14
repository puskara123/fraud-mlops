.PHONY: help venv doctor lint test-contracts kind-check cp0

VENV ?= .venv
PY := $(VENV)/bin/python
CHECK_CLUSTER := cp0-check

help:
	@echo "make venv            create .venv and install dev requirements"
	@echo "make doctor          check this machine (scripts/doctor.sh)"
	@echo "make lint            ruff on Python code"
	@echo "make test-contracts  validate schemas, examples and policy.yaml"
	@echo "make kind-check      create, verify and delete a throwaway kind cluster"
	@echo "make cp0             every CP0 acceptance check in order"

venv:
	python3 -m venv $(VENV)
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements-dev.txt

doctor:
	bash scripts/doctor.sh

lint:
	$(VENV)/bin/ruff check tests

test-contracts:
	$(PY) -m pytest tests/contracts

kind-check:
	kind create cluster --config kubernetes/kind-config.yaml --name $(CHECK_CLUSTER) --wait 120s
	kubectl --context kind-$(CHECK_CLUSTER) get nodes
	docker exec $(CHECK_CLUSTER)-control-plane grep -q '^syncFrequency: 10s' /var/lib/kubelet/config.yaml \
		&& echo "kubelet syncFrequency is 10s" || (echo "kubelet syncFrequency patch not applied"; kind delete cluster --name $(CHECK_CLUSTER); exit 1)
	docker port $(CHECK_CLUSTER)-control-plane | grep -q '30080/tcp -> 0.0.0.0:8000' \
		&& echo "port 30080 is mapped to localhost:8000" || (echo "port mapping missing"; kind delete cluster --name $(CHECK_CLUSTER); exit 1)
	kind delete cluster --name $(CHECK_CLUSTER)

cp0: doctor lint test-contracts kind-check
	@echo "CP0 checks passed"

# ---- Platform (Harjot, CP3) -------------------------------------------------------------
.PHONY: cluster jenkins-kubeconfig up down

# Creates the kind cluster "fraud" if missing (no sudo needed), then gives Jenkins its kubeconfig.
cluster:
	kind get clusters | grep -qx fraud || kind create cluster --config kubernetes/kind-config.yaml --wait 120s
	kubectl --context kind-fraud get nodes
	$(MAKE) jenkins-kubeconfig

jenkins-kubeconfig:
	kind export kubeconfig --name fraud --kubeconfig /tmp/jenkins-kubeconfig
	sudo mkdir -p /var/lib/jenkins/.kube
	sudo install -o jenkins -g jenkins -m 600 /tmp/jenkins-kubeconfig /var/lib/jenkins/.kube/config
	rm -f /tmp/jenkins-kubeconfig
	sudo -u jenkins kubectl --context kind-fraud get nodes

# Brings the whole platform back after a reboot or `wsl --shutdown`.
up:
	set -a; . ./.secrets.local; set +a; docker compose --profile vault --profile elk up -d
	scripts/vault_bootstrap.sh
	docker start fraud-control-plane >/dev/null 2>&1 || $(MAKE) cluster
	sudo systemctl start jenkins
	@echo "Now run: tmux new -s ngrok 'ngrok http 8080 --url https://drilling-dart-parabola.ngrok-free.dev'"

down:
	docker compose --profile vault --profile elk stop
	docker stop fraud-control-plane >/dev/null 2>&1 || true
