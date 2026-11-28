# Spark driver image for the batch jobs in pipelines/.
#
# Lives here rather than a top-level docker/ to match the repo's convention:
# backend/docker/ serves backend, frontend/docker/ serves frontend.
#
# Built from the repo ROOT, like the app service, because the jobs import ml/.
#
# ONE SPARK VERSION, NOT TWO
# --------------------------
# The pyspark wheel bundles Spark's own jars, so this image installs no Spark
# distribution and is NOT based on apache/spark. Basing on apache/spark and also
# pip-installing pyspark leaves two Spark versions to keep aligned by hand, and
# the mismatch surfaces as an unreadable Py4J traceback. Here the only version
# that exists is the one uv.lock pins: pyspark 4.3.0.
#
# JAVA 21, NAMED EXPLICITLY
# -------------------------
# Spark 4 supports Java 17 and 21. This base is Debian 13 (trixie), which ships
# NO openjdk-17 — only 21 and 25. `default-jre-headless` could therefore resolve
# to 25, which is outside Spark's supported range and fails on JVM module
# access. That is the same trap as a host JDK being too new, so the version is
# pinned rather than inferred.

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:${PATH}" \
    # The repo root is the import root. [tool.uv] package = false means backend/
    # and ml/ are never installed, so something has to put the root on sys.path
    # — the same reason pyproject.toml sets pytest's pythonpath.
    PYTHONPATH=/app \
    # Spark launches Python workers by name; point them at the venv rather than
    # whatever `python3` resolves to.
    PYSPARK_PYTHON=/opt/venv/bin/python \
    PYSPARK_DRIVER_PYTHON=/opt/venv/bin/python \
    # Stops Spark guessing a routable hostname inside the container network.
    SPARK_LOCAL_IP=127.0.0.1 \
    # Air gap: fail with "not in cache" rather than reaching for huggingface.co.
    # No model is baked in — ETL jobs do not embed.
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /bin/

# procps gives Spark's launcher scripts `ps`; its absence fails obscurely.
RUN apt-get update \
    && apt-get install -y --no-install-recommends openjdk-21-jre-headless procps \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/hf /lake

WORKDIR /app

# Dependencies before source, so editing a job does not re-resolve them.
#
# --only-group, NOT --group. `--group lake` would ALSO install the whole
# [project] dependency set — torch, chromadb, langchain, sentence-transformers —
# none of which any job here imports: measured, that produced an 8.22 GB image.
# --only-group installs the group and nothing else, so the lake group in
# pyproject.toml names pandas/numpy/scikit-learn itself. It also makes --no-dev
# redundant, since pytest and ruff are a different group.
#
# The duplication is of CONSTRAINTS only. uv.lock pins the resolved versions, so
# this image and the app image get byte-identical pandas, numpy and sklearn — a
# divergence would have to be introduced in the lock, where it is reviewable.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --only-group lake

COPY . .

# No ENTRYPOINT and no CMD, on purpose. A single-node local[*] driver is not a
# daemon: it starts, runs one job and exits. Jobs are invoked per run with
#
#   docker compose -f docker-compose.dev.yaml run --rm spark python pipelines/<job>.py
#
# A default long-running command would hold RAM that the app and any local model
# also want.
