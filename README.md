# fraud-mlops

Real-time payment fraud decisioning with a fully automated lifecycle: GitHub → Jenkins →
tests, model gate and image scan → Docker Hub → Ansible → Kubernetes (kind) → ELK, plus
drift-triggered retraining, shadow evaluation and promotion through Git.

CSE 816 Software Production Engineering, IIIT Bangalore. Trained on PaySim, a synthetic dataset:
this is an engineering project, not a claim about real fraud.

## Quick start

```bash
make venv            # .venv with test and lint tools
make doctor          # is this machine ready?
make test-contracts  # contracts, examples and policy are consistent
make kind-check      # throwaway kind cluster comes up and goes away
```

## Layout

| Path | Contents | Checkpoint |
| --- | --- | --- |
| `contracts/` | Frozen interfaces: API, logs, policy, features, model bundle, image | CP0 |
| `policy/` | Hot-reloaded decision policy | CP0, CP4 |
| `ml/` | Features, training, gates, model bundles | CP1, CP5 |
| `app/` | FastAPI decisioning service | CP2 |
| `jenkins/`, `ansible/`, `kubernetes/` | Pipelines, roles, manifests | CP3, CP4 |
| `monitoring/` | Logstash pipeline, index template, Kibana dashboard | CP4 |
| `drift_detection/` | Drift checks and shadow evaluation | CP5 |
| `load_testing/` | Locust profiles | CP4 |
| `docs/checkpoints/` | Frozen spec for each checkpoint | all |

## Minimum machine

16 GB RAM (12 GB given to WSL), 4 cores, Ubuntu 24.04 on WSL2 with systemd, Docker Engine.
