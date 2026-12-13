FROM python:3.12-slim AS build
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
# Changing APT_REFRESH (the pipeline passes the build date) re-runs the OS upgrade
# layer so security fixes are picked up instead of a stale cached layer.
ARG APT_REFRESH=0
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home app
COPY --from=build /install /usr/local
WORKDIR /app
COPY app/ app/
COPY ml/__init__.py ml/features.py ml/reasons.yaml ml/
COPY ml/models/ ml/models/
COPY contracts/features.json contracts/
ARG BUILD_TAG=dev
ENV BUILD_TAG=${BUILD_TAG} MODELS_DIR=/app/ml/models POLICY_PATH=/etc/fraud/policy.yaml PYTHONUNBUFFERED=1
USER 10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
