# Orchestrateur multi-agents — image minimale, utilisateur non privilégié
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    AIORG_HOME=/app \
    AIORG_DATA_DIR=/app/data

WORKDIR /app/orchestrator
COPY pyproject.toml ./
COPY aiorg ./aiorg
RUN pip install --no-compile . \
    && useradd --system --uid 10001 --home-dir /app aiorg \
    && mkdir -p /app/data /app/config /app/agents \
    && chown -R aiorg:aiorg /app/data

COPY tests ./tests
USER aiorg
EXPOSE 8800

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8800/health', timeout=4).status == 200 else 1)"

CMD ["python", "-m", "aiorg", "serve"]
