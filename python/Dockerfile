FROM python:3.12-slim AS sandbox
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    PATH="/app/python/.venv/bin:${PATH}" HOME=/home/aiops
WORKDIR /app/python
COPY python/requirements-core.txt .
RUN /usr/local/bin/python -m venv .venv && .venv/bin/python -m pip install --no-cache-dir -r requirements-core.txt \
    && useradd --create-home --uid 10001 aiops && mkdir -p /data/topology && chown -R aiops:aiops /data
COPY LICENSE THIRD_PARTY_NOTICES.md /app/
COPY python/ ./
USER aiops
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

FROM sandbox AS full
USER root
WORKDIR /app
COPY run_three_agents.py ./
COPY third_party/rca-engine/ third_party/rca-engine/
RUN /usr/local/bin/python -m venv python/.venv-rca \
    && python/.venv-rca/bin/python -m pip install --no-cache-dir -e third_party/rca-engine \
    && mkdir -p /home/aiops/diagnosis && chown aiops:aiops /home/aiops/diagnosis
USER aiops
CMD ["python", "run_three_agents.py", "--serve", "--host", "0.0.0.0"]
