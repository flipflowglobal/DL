# JDL.X Cluster Server — Setup & Run Guide

## Prerequisites

- Node.js v20+ (v22+ recommended)
- npm
- Windows / Linux / macOS

## Quick Start

No configuration needed. The server runs with sensible defaults out of the box.

### Linux / macOS

```bash
chmod +x start.sh
./start.sh
```

### Windows (PowerShell)

```powershell
powershell -ExecutionPolicy Bypass -File start.ps1
```

The script handles everything automatically:
1. Validates Node.js v20+ and npm are installed
2. Installs dependencies if missing
3. Runs TypeScript type check (0 errors)
4. Builds production bundle to `dist/server.mjs`
5. Launches the server on `http://0.0.0.0:3004`

## Optional: Environment Overrides

All variables have built-in defaults. Override any via environment:

```bash
# Linux/macOS
PORT=8080 CLUSTER_NAME=MyCluster ./start.sh

# Windows PowerShell
$env:PORT="8080"; $env:CLUSTER_NAME="MyCluster"; .\start.ps1
```

| Variable | Default | Description |
|----------|---------|-------------|
| `PORT` | `3004` | HTTP/WS listen port |
| `CLUSTER_NAME` | `JDL.X-Cluster` | Cluster display name |
| `CPU_CORES` | `0` (all) | Local CPU cores to use |
| `CLUSTER_API_TOKEN` | (empty) | API auth token (empty = open) |
| `WS_AUTH_TOKEN` | (empty) | WebSocket auth token |
| `ALLOWED_ORIGINS` | `*` | CORS origins (comma-separated) |
| `TASK_HISTORY_TTL_MS` | `3600000` | Task history retention (1hr) |
| `TASK_CLEANUP_INTERVAL_MS` | `300000` | Cleanup sweep interval (5min) |

## Manual Run (without scripts)

```bash
npm install
npx tsc --noEmit
npm run build
node dist/server.mjs
```

Or for development (no build step):

```bash
npm install
npx tsx server.ts
```

## Verify Server

```bash
# Health
curl http://127.0.0.1:3004/api/cluster/health

# Stats
curl http://127.0.0.1:3004/api/cluster/stats

# Topology
curl http://127.0.0.1:3004/api/cluster/topology

# Workers
curl http://127.0.0.1:3004/api/cluster/workers

# Dispatch mempool scan
curl -X POST http://127.0.0.1:3004/api/cluster/scan/mempool \
  -H "Content-Type: application/json" \
  -d '{"chain":"ethereum","max_txns":100}'

# Dispatch path finding
curl -X POST http://127.0.0.1:3004/api/cluster/find/paths \
  -H "Content-Type: application/json" \
  -d '{"chain":"ethereum","token_in":"0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48","token_out":"0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2","amount_in":"1000000"}'

# Batch dispatch
curl -X POST http://127.0.0.1:3004/api/cluster/dispatch/batch \
  -H "Content-Type: application/json" \
  -d '{"tasks":[{"type":"mempool_scan","params":{"chain":"ethereum","max_txns":50},"chain":"ethereum"},{"type":"risk_assessment","params":{"chain":"ethereum","targets":["0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"]},"chain":"ethereum"}]}'

# JDL.X bridge status
curl http://127.0.0.1:3004/api/jdlx/cluster/status
```

## Connect Remote Device Workers

On a remote machine with GPU/CPU to contribute:

```bash
cd worker-client
npm install
npx tsx worker.ts
```

The worker client connects via WebSocket to `ws://<server-ip>:3004/ws/worker`.

## Process Manager (optional)

```bash
npm install -g pm2
pm2 start node -- dist/server.mjs --name jdlx-cluster
pm2 save
pm2 startup
```

```bash
pm2 stop jdlx-cluster
pm2 delete jdlx-cluster
```

## API Endpoints

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| GET | `/api/cluster/health` | No | Health check |
| GET | `/api/cluster/stats` | No | Cluster statistics |
| GET | `/api/cluster/workers` | No | List all workers |
| GET | `/api/cluster/topology` | No | Cluster topology & GPU info |
| GET | `/api/cluster/tasks` | No | List tasks (filter by status/type) |
| GET | `/api/cluster/task/:id` | No | Get single task result |
| POST | `/api/cluster/scan/mempool` | Yes | Dispatch mempool scan |
| POST | `/api/cluster/find/paths` | Yes | Dispatch path finding |
| POST | `/api/cluster/assess/risk` | Yes | Dispatch risk assessment |
| POST | `/api/cluster/dispatch/batch` | Yes | Batch dispatch (up to 100) |
| POST | `/api/cluster/task/cancel/:id` | No | Cancel a task |
| POST | `/api/cluster/task/cancel-all` | No | Cancel all pending |
| GET | `/api/jdlx/cluster/status` | No | JDL.X bridge status |
| POST | `/api/jdlx/cluster/dispatch` | No | JDL.X bridge dispatch |

## WebSocket Endpoints

| Path | Purpose |
|------|---------|
| `ws://host:3004/ws` | Control (stats, queries) |
| `ws://host:3004/ws/worker` | Remote device workers (CPU+GPU) |
| `ws://host:3004/ws/stream` | Event stream (task completions) |
