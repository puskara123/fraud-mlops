# CP0 · Contracts and environment

| | |
| --- | --- |
| Status | Frozen on 25 Nov 2026 (tag `cp0-spec`) |
| Owners | Both. Member A: contracts and contract tests. Member B: environment, repo skeleton, kind config |
| Target | Done 25 Nov 2026 (tag `cp0-done`) |
| Depends on | Nothing |

## Goal

Freeze every interface that later checkpoints depend on, and prove the laptop can run the stack.
After CP0, the ML track (CP1, CP2) and the platform track (CP3, CP4) can be built in parallel
without waiting for each other, because each builds against these contracts and not against
the other's code.

## Frozen decisions

| Topic | Decision |
| --- | --- |
| Repository | GitHub repo `fraud-mlops`, public, default branch `main`. PaySim data is never committed. |
| Branching | Short-lived branches `cpN/<topic>`, merged by pull request reviewed by the other member. Jenkins ML jobs (CP5) push directly to `main`, so `main` is not protected. |
| Tags | `cpN-spec` when a checkpoint spec is merged, `cpN-done` when its acceptance tests pass. |
| Python | 3.12 (Ubuntu 24.04 default), project virtual environment `.venv`. |
| Container runtime | Docker Engine inside WSL2 (not Docker Desktop), with the Compose plugin. |
| Kubernetes | kind `v0.33.0`, one control-plane node, using that release's default (digest-pinned) node image. NodePort 30080 is mapped to `localhost:8000`. Kubelet `syncFrequency: 10s`. |
| Ansible | Ubuntu `ansible` package plus `kubernetes.core` and `python3-kubernetes`, installed system-wide so the `jenkins` user can use them in CP3. |
| API | `contracts/api.schema.json`. Inputs mirror PaySim pre-authorisation fields in snake_case; `txn_id` is supplied by the caller. |
| Decision rules | `contracts/README.md`: model thresholds, blocklist (decline), hard limits (at least review), stricter outcome wins, up to 3 risk-raising reasons. |
| Logs | `contracts/log_event.schema.json`: 9 event types; account names, payees and keys are rejected by the schema. Field `event_type` (not `event`) so Logstash needs no rename. |
| Policy | `contracts/policy.schema.json`, file `policy/policy.yaml`, versions `p1`, `p2`, ... Thresholds name the model they belong to. |
| Features | `contracts/features.json`: 14 features in a fixed order, each with a reason code. |
| Model bundles | `contracts/bundle.md` and `bundle_metadata.schema.json`. Versions `v1`, `v2`, ...; `fixture` reserved for the test model. Pointer files `current.txt`, `challenger.txt`. |
| Image | `contracts/image.md`: port 8000, `/health`, `/ready`, `/`, uid 10001, environment variables listed there. |

## Deliverables

- `contracts/`: four JSON schemas, `features.json`, `README.md`, `bundle.md`, `image.md`, and 47 examples
  (valid and invalid) under `contracts/examples/`.
- `policy/policy.yaml` (version `p1`, placeholder thresholds for the fixture model).
- `tests/contracts/test_contracts.py`.
- `scripts/doctor.sh`, `kubernetes/kind-config.yaml`, `Makefile`.
- Repo skeleton: `app/`, `ml/models/`, `drift_detection/reference/`, `jenkins/`, `ansible/roles/`,
  `monitoring/`, `load_testing/`, `data/`, plus `pytest.ini`, `ruff.toml`, `requirements-dev.txt`,
  `.gitignore`, `.gitattributes`, `.env.example`, `README.md`.

## Out of scope

Application code, ML code, Jenkins jobs, Ansible roles, Docker images, Vault. Tools needed only
later (Trivy, gitleaks, ngrok, the PaySim download) may be installed during CP0 but are not checked.

## Acceptance tests

- [ ] `make doctor` reports 0 failures on the demo laptop (warnings for later checkpoints are allowed).
      The other laptop needs only Git, Python 3.12, Docker Engine and `make`.
- [ ] `make test-contracts` passes: every schema is valid, every example behaves as its folder says,
      `policy.yaml` is valid, and the contracts agree with each other.
- [ ] `make lint` passes.
- [ ] On the demo laptop, `make kind-check` creates a throwaway cluster, confirms the node is Ready, the 10s sync
      period and the 30080 to 8000 mapping, and deletes it.
- [ ] Both members have commits on `main`, and each merged pull request was reviewed by the other.

## Change procedure after the freeze

Append a dated entry below with what changed and why, get the other member's approval in the pull
request, and update every example and test the change touches in the same pull request.

## Change log

- 25 Nov 2026: frozen.
