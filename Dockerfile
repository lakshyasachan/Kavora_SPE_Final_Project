# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# Kavora fraud-detection image (one image, three roles: api | monitor | simulator)
#   docker build --target test    -t kavora-test .   -> unit-test image (CI)
#   docker build --target runtime -t kavora .        -> production image
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS base
# OMP_NUM_THREADS=1: one request = one core. Without it scikit-learn starts an
# OpenMP thread team per prediction and concurrent requests oversubscribe the CPU.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# ----------------------------------------------------------------- test stage
FROM base AS test
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
COPY pytest.ini .
COPY kavora ./kavora
COPY tests ./tests
CMD ["python", "-m", "pytest", "--junitxml=/tmp/reports/junit.xml", "-p", "no:cacheprovider"]

# -------------------------------------------------------------- runtime stage
FROM base AS runtime
ARG BUILD_NUMBER=local
ARG GIT_COMMIT=dev
ENV BUILD_NUMBER=${BUILD_NUMBER} \
    GIT_COMMIT=${GIT_COMMIT} \
    MODEL_BUNDLE_DIR=/app/models/bundled
COPY kavora ./kavora
# Train the baseline model at build time: every image ships a working,
# versioned model whose metrics are re-checked by the CI quality gate.
RUN python -m kavora.ml.train --out /app/models/bundled \
 && useradd --uid 10001 --create-home kavora \
 && chown -R kavora /app
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2)"
CMD ["uvicorn", "kavora.api.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-access-log", "--timeout-graceful-shutdown", "20"]
