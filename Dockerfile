# ── AUREON Production Dockerfile ───────────────────────────────────────────────
# Multi-stage build for lean production images.
#
# Targets:
#   docker build --target api  -t aureon-api .     # FastAPI server
#   docker build --target bot  -t aureon-bot .     # Trading bot CLI
#
# Usage:
#   docker build --target api -t aureon-api .
#   docker run -d --env-file .env -p 8010:8010 --name aureon-api aureon-api
#
#   docker build --target bot -t aureon-bot .
#   docker run -d --env-file .env -e TRADE_MODE=paper --name aureon-bot aureon-bot

# ── Stage 1: Base Python ─────────────────────────────────────────────────────
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# System deps for web3, numpy, solcx
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc g++ libffi-dev libssl-dev curl \
    && rm -rf /var/lib/apt/lists/*

# ── Stage 2: Dependencies ─────────────────────────────────────────────────────
FROM base AS deps

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ── Stage 3: API server ──────────────────────────────────────────────────────
FROM deps AS api

COPY . .

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -sf http://localhost:8010/health || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8010", "--workers", "2"]

# ── Stage 4: Trading bot ─────────────────────────────────────────────────────
FROM deps AS bot

COPY . .

CMD ["python", "trade.py"]
