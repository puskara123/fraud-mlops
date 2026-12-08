# Container image contract (frozen at CP0)

Both the CP3 placeholder image and the real CP2 image must satisfy this, so the pipeline,
manifests and smoke test never change when the real app replaces the placeholder.

## Image

- Repository: `<dockerhub-user>/fraud-api`. Tag: `<BUILD_NUMBER>-<git sha, 7 chars>`. `latest` is never deployed.
- Base: `python:3.12-slim`. Runs as a non-root user, uid 10001.
- Listens on port **8000** inside the container.

## HTTP routes

| Route | Auth | Contract |
| --- | --- | --- |
| `GET /health` | none | 200 with `HealthResponse`. Liveness: the process is up. |
| `GET /ready` | none | 200 with `ReadyResponse` (`status: ready`), or 503 (`status: not_ready`, with `reason`). |
| `GET /` | none | HTML page showing `build_tag`, champion, challenger and policy versions. |
| `POST /v1/score` | `X-API-Key` | `ScoreRequest` to `ScoreResponse` |
| `POST /v1/feedback` | `X-API-Key` | `FeedbackRequest` to `FeedbackResponse`, status 202 |
| `GET /v1/policy` | `X-API-Key` | `PolicyView` |

The placeholder image implements only the first three.

## Environment variables

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `API_KEY` | yes | none | Shared key checked against `X-API-Key` |
| `BUILD_TAG` | yes | none | Image tag, shown on `/` and in every log event |
| `POLICY_PATH` | no | `/etc/fraud/policy.yaml` | Mounted policy file (ConfigMap volume, no subPath) |
| `MODELS_DIR` | no | `/app/ml/models` | Bundle root inside the image |
| `LOGSTASH_HOST` | no | `host.docker.internal` | Logstash TCP host |
| `LOGSTASH_PORT` | no | `5000` | Logstash TCP port |
| `POD_NAME` | no | hostname | Set from the Downward API in Kubernetes |
| `LOG_LEVEL` | no | `INFO` | Python log level |
| `POLICY_POLL_SECONDS` | no | `5` | How often the policy file hash is checked |

## Mounted files

- `/etc/fraud/policy.yaml` from the `fraud-policy` ConfigMap (whole-directory mount, never `subPath`).
