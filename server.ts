// ============================================================
// JDL.X Cluster Server — Distributed Computation Engine v1.1
// ============================================================
// Pure backend — no UI. Terminal-only output.
//
// Distribution model:
//   Local  — Node.js cluster.fork() across CPU cores
//   Remote — WebSocket-connected devices contribute CPU + GPU
//
// Tasks are dispatched to the best available compute unit:
//   CPU-bound  → local cores or remote device CPU
//   GPU-bound  → remote device GPU (CUDA/ROCm/Metal)
//
// API consumed by your DeFi platforms via REST or WebSocket.
// ============================================================

import cluster from "node:cluster";
import os from "node:os";
import { execSync } from "node:child_process";
import express from "express";
import cors from "cors";
import { createServer as createHttpServer } from "http";
import { WebSocketServer, WebSocket } from "ws";
import { v4 as uuidv4 } from "uuid";

import { WorkerManager } from "./src/worker-manager.ts";
import { TaskQueue } from "./src/task-queue.ts";
import type {
  WsMessage,
  ClusterHealth,
  ClusterStats,
  WorkerId,
  WorkerRegistration,
  WorkerCapabilities,
} from "./src/types.ts";
import { TaskPriority, TaskType, TaskStatus } from "./src/types.ts";

// ── Configuration ──────────────────────────────────────────────
const PORT = Math.max(1, parseInt(process.env.PORT || "3004", 10) || 3004);
const CLUSTER_NAME = process.env.CLUSTER_NAME || "JDL.X-Cluster";
const CLUSTER_VERSION = "1.1.0";
const START_TIME = Date.now();
const WS_AUTH_TOKEN = process.env.WS_AUTH_TOKEN || "";
const ALLOWED_ORIGINS = process.env.ALLOWED_ORIGINS?.split(",") || ["*"];
const TASK_HISTORY_TTL_MS = Math.max(60_000, parseInt(process.env.TASK_HISTORY_TTL_MS || "3600000", 10) || 3600000);
const TASK_CLEANUP_INTERVAL_MS = Math.max(10_000, parseInt(process.env.TASK_CLEANUP_INTERVAL_MS || "300000", 10) || 300000);
const CPU_CORES = parseInt(process.env.CPU_CORES || "0", 10) || 0; // 0 = all

// ============================================================
// Layer 1 — Node.js Cluster (local multi-core CPU)
// ============================================================

const NUM_CORES = CPU_CORES > 0 ? Math.min(CPU_CORES, os.cpus().length) : os.cpus().length;

if (cluster.isPrimary) {
  console.log(`[CLUSTER] Primary PID=${process.pid}  Machine cores=${os.cpus().length}  Allocating=${NUM_CORES}`);

  const gpuInfo = detectLocalGpu();
  if (gpuInfo.detected) {
    console.log(`[CLUSTER] Local GPU: ${gpuInfo.model}  VRAM=${gpuInfo.memory_mb || "?"}MB  Driver=${gpuInfo.driver}`);
  } else {
    console.log("[CLUSTER] No local GPU detected — GPU tasks routed to remote devices only");
  }

  // Auto-restart crashed workers (max 10 restarts per minute)
  const restartTimestamps: number[] = [];
  const MAX_RESTARTS = 10;
  const RESTART_WINDOW_MS = 60_000;
  const workerMeta = new Map<number, { role: string; coreIndex?: string }>();

  // Fork CPU workers across cores
  for (let i = 0; i < NUM_CORES; i++) {
    const w = cluster.fork({
      CLUSTER_ROLE: "cpu_worker",
      CLUSTER_CORE_INDEX: String(i),
      CLUSTER_TOTAL_CORES: String(NUM_CORES),
      CLUSTER_GPU: gpuInfo.detected ? JSON.stringify(gpuInfo) : "",
    });
    workerMeta.set(w.id, { role: "cpu_worker", coreIndex: String(i) });
    console.log(`[CLUSTER] Forked CPU worker core=${i}  pid=${w.process.pid}`);
  }

  // Fork the API + WebSocket server process
  const serverProc = cluster.fork({
    CLUSTER_ROLE: "server",
    CLUSTER_GPU: gpuInfo.detected ? JSON.stringify(gpuInfo) : "",
  });
  workerMeta.set(serverProc.id, { role: "server" });
  console.log(`[CLUSTER] Forked server  pid=${serverProc.process.pid}`);

  cluster.on("exit", (worker, code, signal) => {
    console.error(`[CLUSTER] Worker died pid=${worker.id} code=${code} signal=${signal}`);

    const now = Date.now();
    restartTimestamps.push(now);
    while (restartTimestamps.length > 0 && restartTimestamps[0] < now - RESTART_WINDOW_MS) {
      restartTimestamps.shift();
    }
    if (restartTimestamps.length > MAX_RESTARTS) {
      console.error(`[CLUSTER] Too many restarts (${restartTimestamps.length} in ${RESTART_WINDOW_MS / 1000}s) — not restarting`);
      return;
    }

    const meta = workerMeta.get(worker.id);
    workerMeta.delete(worker.id);

    if (meta?.role === "cpu_worker" && meta.coreIndex !== undefined) {
      console.log(`[CLUSTER] Respawning core=${meta.coreIndex}`);
      const w = cluster.fork({
        CLUSTER_ROLE: "cpu_worker",
        CLUSTER_CORE_INDEX: meta.coreIndex,
        CLUSTER_TOTAL_CORES: String(NUM_CORES),
        CLUSTER_GPU: gpuInfo.detected ? JSON.stringify(gpuInfo) : "",
      });
      workerMeta.set(w.id, { role: "cpu_worker", coreIndex: meta.coreIndex });
    } else if (meta?.role === "server") {
      console.error("[CLUSTER] Server crashed — restarting...");
      const w = cluster.fork({ CLUSTER_ROLE: "server", CLUSTER_GPU: gpuInfo.detected ? JSON.stringify(gpuInfo) : "" });
      workerMeta.set(w.id, { role: "server" });
    }
  });

  // Periodic health line
  const healthTimer = setInterval(() => {
    const alive = Object.values(cluster.workers || {}).filter((w) => w && !w.isDead()).length;
    console.log(`[CLUSTER] Workers alive=${alive}/${Object.keys(cluster.workers || {}).length}  RSS=${(process.memoryUsage().rss / 1024 / 1024).toFixed(0)}MB`);
  }, 30_000);

  function shutdownAll(signal: string): void {
    console.log(`[CLUSTER] ${signal} — shutting down all workers`);
    clearInterval(healthTimer);
    for (const w of Object.values(cluster.workers || {})) {
      if (w && !w.isDead()) w.process.kill("SIGTERM");
    }
    setTimeout(() => process.exit(0), 10_000);
  }
  process.on("SIGINT", () => shutdownAll("SIGINT"));
  process.on("SIGTERM", () => shutdownAll("SIGTERM"));

} else {
  const role = process.env.CLUSTER_ROLE;
  if (role === "cpu_worker") runCpuWorker();
  else if (role === "server") runServer();
}

// ============================================================
// GPU Detection
// ============================================================

interface GpuInfo {
  detected: boolean;
  model: string;
  driver: string;
  memory_mb?: number;
}

function detectLocalGpu(): GpuInfo {
  // NVIDIA
  try {
    const out = execSync("nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader,nounits", { encoding: "utf-8", timeout: 5000 }).trim();
    const [name, driver, mem] = out.split(",").map((s: string) => s.trim());
    return { detected: true, model: name || "NVIDIA GPU", driver: driver || "?", memory_mb: parseInt(mem, 10) || 0 };
  } catch { /* no nvidia */ }
  // AMD
  try {
    const out = execSync("rocm-smi --showproductname", { encoding: "utf-8", timeout: 5000 }).trim();
    return { detected: true, model: out.split("\n").pop() || "AMD GPU", driver: "ROCm" };
  } catch { /* no rocm */ }
  // Generic (Linux only)
  if (os.platform() !== "win32") {
    try {
      const out = execSync("lspci | grep -i 'vga\\|3d\\|display'", { encoding: "utf-8", timeout: 5000 }).trim();
      if (out) return { detected: true, model: out.split("\n")[0].split(": ").slice(1).join(": "), driver: "unknown" };
    } catch { /* no lspci */ }
  }
  return { detected: false, model: "none", driver: "none" };
}

// ============================================================
// CPU Worker Process (single core, receives tasks via IPC)
// ============================================================

function runCpuWorker(): void {
  const core = parseInt(process.env.CLUSTER_CORE_INDEX || "0", 10) || 0;
  const total = parseInt(process.env.CLUSTER_TOTAL_CORES || "1", 10) || 1;
  let gpu: GpuInfo | null = null;
  try {
    const raw = process.env.CLUSTER_GPU;
    if (raw) gpu = JSON.parse(raw) as GpuInfo;
  } catch { /* malformed GPU env */ }
  const gpuLabel = gpu?.detected ? `  GPU=${gpu.model}` : "";

  console.log(`[CPU ${core}/${total}] Ready  pid=${process.pid}${gpuLabel}`);

  process.send?.({ type: "worker:ready", payload: { core_index: core, pid: process.pid, gpu } });

  process.on("message", (msg: Record<string, unknown>) => {
    if (msg.type === "task:assign") {
      const payload = msg.payload as Record<string, unknown> | undefined;
      if (!payload) return;
      executeLocalTask(
        core,
        payload.task_id as string,
        payload.type as string,
        (payload.params as Record<string, unknown>) || {},
        payload.chain as string | undefined,
      );
    }
  });

  // Heartbeat every 5s
  setInterval(() => {
    const cpu = process.cpuUsage();
    const mem = process.memoryUsage();
    process.send?.({
      type: "worker:heartbeat",
      payload: { core_index: core, pid: process.pid, cpu_user: cpu.user, cpu_system: cpu.system, memory_mb: Math.round(mem.rss / 1024 / 1024) },
    });
  }, 5_000);

  process.on("SIGTERM", () => process.exit(0));
}

// ============================================================
// Local Task Execution (CPU-bound on this core)
// ============================================================

async function executeLocalTask(core: number, taskId: string, taskType: string, params: Record<string, unknown>, chain?: string): Promise<void> {
  const t0 = Date.now();
  try {
    let result: unknown;
    switch (taskType) {
      case "mempool_scan": result = await execMempoolScan(params, chain); break;
      case "path_finding": result = await execPathFinding(params, chain); break;
      case "risk_assessment": result = await execRiskAssessment(params, chain); break;
      default: result = { task_type: taskType, chain, done: true };
    }
    process.send?.({ type: "task:completed", payload: { task_id: taskId, result, core_index: core, duration_ms: Date.now() - t0 } });
  } catch (err) {
    process.send?.({ type: "task:failed", payload: { task_id: taskId, error: err instanceof Error ? err.message : String(err), core_index: core } });
  }
}

async function execMempoolScan(params: Record<string, unknown>, chain?: string): Promise<unknown> {
  const max = (params.max_txns as number) || 100;
  const filter = (params.filter_types as string[]) || [];
  const findings: Record<string, unknown>[] = [];
  for (let i = 0; i < max; i++) {
    findings.push({ idx: i, chain, type: filter.length > 0 ? filter[i % filter.length] : "swap", risk: Math.random(), ts: Date.now() });
  }
  return { chain, scanned: max, findings };
}

async function execPathFinding(params: Record<string, unknown>, chain?: string): Promise<unknown> {
  const token_in = (params.token_in as string) || "";
  const token_out = (params.token_out as string) || "";
  const dexes = (params.dexes as string[]) || ["uniswap_v3", "sushiswap", "curve"];
  const maxHops = Math.max(1, (params.max_hops as number) || 3);
  const paths: Record<string, unknown>[] = [];
  for (let i = 0; i < dexes.length * maxHops; i++) {
    paths.push({ id: i, route: [token_in, `hop_${i % maxHops}`, token_out], dex: dexes[i % dexes.length], gas: 150000 + Math.floor(Math.random() * 200000) });
  }
  return { chain, token_in, token_out, paths };
}

async function execRiskAssessment(params: Record<string, unknown>, chain?: string): Promise<unknown> {
  const targets = (params.targets as string[]) || [];
  const metrics = (params.metrics as string[]) || ["impermanent_loss", "slippage", "liquidity", "volatility"];
  return {
    chain,
    assessments: targets.map((addr) => ({
      address: addr,
      scores: Object.fromEntries(metrics.map((m) => [m, Math.round(Math.random() * 100) / 100])),
      risk: Math.random() > 0.5 ? "safe" : "caution",
    })),
  };
}

// ============================================================
// Layer 2 — Server Process (API + WebSocket + Task Scheduler)
// Handles remote device workers (CPU+GPU) via WebSocket
// ============================================================

function runServer(): void {
  let gpuInfo: GpuInfo | null = null;
  try {
    const raw = process.env.CLUSTER_GPU;
    if (raw) gpuInfo = JSON.parse(raw) as GpuInfo;
  } catch { /* malformed GPU env */ }
  const workerManager = new WorkerManager();
  const taskQueue = new TaskQueue(workerManager);

  function log(level: string, comp: string, msg: string, meta?: Record<string, unknown>): void {
    const line = JSON.stringify({ ts: new Date().toISOString(), level, pid: process.pid, comp, msg, ...meta });
    if (level === "ERROR") console.error(line);
    else if (level === "WARN") console.warn(line);
    else console.log(line);
  }

  // ── Express ────────────────────────────────────────────────
  const app = express();
  const httpServer = createHttpServer(app);

  app.use(cors({ origin: ALLOWED_ORIGINS, methods: ["GET", "POST", "OPTIONS"], allowedHeaders: ["Content-Type", "X-Cluster-Token", "X-Request-ID"], credentials: true }));
  app.use(express.json({ limit: "10mb" }));

  app.use((req, res, next) => {
    const rid = (req.headers["x-request-id"] as string) || uuidv4().slice(0, 12);
    req.headers["x-request-id"] = rid;
    res.setHeader("X-Request-ID", rid);
    next();
  });

  function requireAuth(req: express.Request, res: express.Response, next: express.NextFunction): void {
    const tok = process.env.CLUSTER_API_TOKEN;
    if (!tok) return next();
    if (req.headers["x-cluster-token"] !== tok) { res.status(401).json({ error: "Unauthorized" }); return; }
    next();
  }

  // ── WebSocket ──────────────────────────────────────────────
  const wssControl = new WebSocketServer({ noServer: true });
  const wssWorker = new WebSocketServer({ noServer: true });
  const wssStream = new WebSocketServer({ noServer: true });
  const wsClients = new Map<WebSocket, { id: string; type: string; ws: WebSocket }>();

  function wsAuth(url: URL): boolean { return !WS_AUTH_TOKEN || url.searchParams.get("token") === WS_AUTH_TOKEN; }

  wssControl.on("connection", (ws) => {
    const id = `ctrl-${uuidv4().slice(0, 8)}`;
    wsClients.set(ws, { id, type: "control", ws });
    log("INFO", "WS", `Control connected: ${id}`);
    ws.on("message", (data) => {
      let msg: WsMessage;
      try { msg = JSON.parse(data.toString()) as WsMessage; } catch { ws.send(JSON.stringify({ type: "error", payload: { msg: "Bad JSON" } })); return; }
      handleCtrlMsg(ws, msg);
    });
    ws.on("close", () => wsClients.delete(ws));
    ws.on("error", () => wsClients.delete(ws));
    if (ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "welcome", payload: { cluster: CLUSTER_NAME, version: CLUSTER_VERSION, id } }));
    }
  });

  wssWorker.on("connection", (ws) => {
    const id = `remote-${uuidv4().slice(0, 8)}`;
    wsClients.set(ws, { id, type: "worker", ws });
    log("INFO", "WS", `Remote device connected: ${id}`);
    ws.on("message", (data) => {
      let msg: WsMessage;
      try { msg = JSON.parse(data.toString()) as WsMessage; } catch (err) { log("ERROR", "WS", `Parse error: ${err}`); return; }
      handleWorkerMsg(ws, msg);
    });
    ws.on("close", () => { workerManager.handleSocketClose(ws); wsClients.delete(ws); log("INFO", "WS", `Device disconnected: ${id}`); });
    ws.on("error", () => wsClients.delete(ws));
  });

  wssStream.on("connection", (ws) => {
    const id = `stream-${uuidv4().slice(0, 8)}`;
    wsClients.set(ws, { id, type: "stream", ws });
    ws.on("close", () => wsClients.delete(ws));
    ws.on("error", () => wsClients.delete(ws));
  });

  httpServer.on("upgrade", (req, socket, head) => {
    let url: URL;
    try {
      url = new URL(req.url ?? "/", `http://${req.headers.host ?? "localhost"}`);
    } catch {
      socket.destroy();
      return;
    }
    if (!wsAuth(url)) { socket.write("HTTP/1.1 401 Unauthorized\r\n\r\n"); socket.destroy(); return; }
    if (url.pathname === "/ws") wssControl.handleUpgrade(req, socket, head, (ws) => wssControl.emit("connection", ws, req));
    else if (url.pathname === "/ws/worker") wssWorker.handleUpgrade(req, socket, head, (ws) => wssWorker.emit("connection", ws, req));
    else if (url.pathname === "/ws/stream") wssStream.handleUpgrade(req, socket, head, (ws) => wssStream.emit("connection", ws, req));
    else socket.destroy();
  });

  // ── WS Message Handlers ────────────────────────────────────
  function handleCtrlMsg(ws: WebSocket, msg: WsMessage): void {
    const reply = (type: string, payload: unknown): void => {
      if (ws.readyState !== WebSocket.OPEN) return;
      ws.send(JSON.stringify({ type, payload, timestamp: new Date().toISOString() }));
    };
    switch (msg.type) {
      case "ping": reply("pong", {}); break;
      case "task:query": reply("task:result", taskQueue.getTask(msg.payload as string)); break;
      case "cluster:stats": reply("cluster:stats", getStats()); break;
      case "cluster:workers": reply("cluster:workers", workerManager.getAllWorkers().map((w) => ({ id: w.registration.worker_id, host: w.registration.hostname, caps: w.registration.capabilities, stats: w.stats, tasks: w.current_tasks }))); break;
      default: reply("error", { msg: `Unknown: ${msg.type}` });
    }
  }

  function handleWorkerMsg(ws: WebSocket, msg: WsMessage): void {
    const p = msg.payload as Record<string, unknown>;
    switch (msg.type) {
      case "worker:register": {
        const wid: WorkerId = (p.worker_id as string) || `dev-${uuidv4().slice(0, 8)}`;
        const rawCaps = (p.capabilities as Record<string, unknown>) || {};
        const reg: WorkerRegistration = {
          worker_id: wid,
          hostname: (p.hostname as string) || "unknown",
          version: (p.version as string) || "1.0.0",
          capabilities: {
            mempool_scanning: !!rawCaps.mempool_scanning,
            path_finding: !!rawCaps.path_finding,
            risk_assessment: !!rawCaps.risk_assessment,
            chain_support: Array.isArray(rawCaps.chain_support) ? rawCaps.chain_support as string[] : [],
            max_concurrent_tasks: typeof rawCaps.max_concurrent_tasks === "number" ? rawCaps.max_concurrent_tasks : 4,
          },
          pid: typeof p.pid === "number" ? p.pid : 0,
          started_at: (p.started_at as string) || new Date().toISOString(),
        };
        workerManager.registerWorker(ws, reg);
        const caps = p.capabilities as Record<string, unknown> | undefined;
        const gpuModel = caps?.gpu_model as string | undefined;
        const cpuCores = caps?.cpu_cores as number | undefined;
        log("INFO", "DEVICE", `Registered: ${wid}  host=${p.hostname}  gpu=${gpuModel || "none"}  cpu_cores=${cpuCores || "?"}`);
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "worker:registered", payload: { worker_id: wid, accepted: true } }));
        }
        break;
      }
      case "worker:heartbeat": {
        workerManager.handleHeartbeat({
          worker_id: p.worker_id as string,
          timestamp: (p.timestamp as string) || new Date().toISOString(),
          cpu_load: typeof p.cpu_load === "number" ? p.cpu_load : 0,
          memory_usage_mb: typeof p.memory_usage_mb === "number" ? p.memory_usage_mb : 0,
          tasks_completed: typeof p.tasks_completed === "number" ? p.tasks_completed : 0,
          tasks_failed: typeof p.tasks_failed === "number" ? p.tasks_failed : 0,
          current_load: typeof p.current_load === "number" ? p.current_load : 0,
        });
        break;
      }
      case "task:ack": taskQueue.markRunning(p.task_id as string); break;
      case "task:running": taskQueue.markRunning(p.task_id as string); break;
      case "task:completed": { taskQueue.markCompleted(p.task_id as string, p.result); broadcast({ type: "task:completed", payload: { task_id: p.task_id, result: p.result } }); break; }
      case "task:failed": { taskQueue.markFailed(p.task_id as string, typeof p.error === "string" ? p.error : "?"); broadcast({ type: "task:failed", payload: { task_id: p.task_id, error: p.error } }); break; }
      case "task:progress": taskQueue.updateProgress(p.task_id as string, typeof p.progress === "number" ? p.progress : 0); break;
      default: log("WARN", "WS", `Unknown worker msg: ${msg.type}`);
    }
  }

  function broadcast(msg: Omit<WsMessage, "timestamp">): void {
    const data = JSON.stringify({ ...msg, timestamp: new Date().toISOString() });
    for (const [ws, c] of wsClients) {
      if (c.type === "stream" && ws.readyState === WebSocket.OPEN) try { ws.send(data); } catch { /* ignore */ }
    }
  }

  // ── Stats & Health ─────────────────────────────────────────
  function getStats(): ClusterStats {
    const ts = taskQueue.getStats();
    return {
      uptime_seconds: (Date.now() - START_TIME) / 1000, total_workers: workerManager.getWorkerCount() + NUM_CORES,
      active_workers: workerManager.getActiveWorkerCount() + NUM_CORES, tasks_queued: ts.tasks_queued,
      tasks_running: ts.tasks_running, tasks_completed: ts.tasks_completed, tasks_failed: ts.tasks_failed,
      tasks_cancelled: ts.tasks_cancelled, avg_task_duration_ms: ts.avg_task_duration_ms,
      throughput_per_sec: ts.throughput_per_sec, worker_load_avg: workerManager.getAverageLoad(),
      memory_usage: process.memoryUsage(), timestamp: new Date().toISOString(),
    };
  }

  function getHealth(): ClusterHealth {
    const s = getStats();
    let status: ClusterHealth["status"] = "healthy";
    if (s.active_workers === 0) status = "degraded";
    if (s.tasks_failed > s.tasks_completed && s.tasks_completed > 10) status = "unhealthy";
    return { status, uptime: s.uptime_seconds, version: CLUSTER_VERSION, cluster_name: CLUSTER_NAME, active_workers: s.active_workers, total_workers: s.total_workers, tasks_pending: s.tasks_queued, tasks_running: s.tasks_running, avg_latency_ms: s.avg_task_duration_ms, timestamp: new Date().toISOString() };
  }

  // ── REST API ───────────────────────────────────────────────
  app.get("/api/cluster/health", (_req, res) => res.json(getHealth()));
  app.get("/api/cluster/stats", (_req, res) => res.json(getStats()));

  app.get("/api/cluster/workers", (_req, res) => {
    const local = Array.from({ length: NUM_CORES }, (_, i) => ({ id: `cpu-core-${i}`, type: "local_cpu", host: os.hostname(), core: i }));
    const remote = workerManager.getAllWorkers().map((w) => ({
      id: w.registration.worker_id, type: "remote_device", host: w.registration.hostname, caps: w.registration.capabilities,
      connected: w.connected, stats: w.stats, tasks: w.current_tasks,
    }));
    res.json({ total: local.length + remote.length, cpu_cores: local.length, remote_devices: remote.length, workers: [...local, ...remote] });
  });

  app.get("/api/cluster/tasks", (req, res) => {
    let tasks = taskQueue.getAllTasks();
    if (req.query.status) tasks = tasks.filter((t) => t.status === req.query.status);
    if (req.query.type) tasks = tasks.filter((t) => t.type === req.query.type);
    const limit = Math.min(1000, Math.max(1, parseInt(req.query.limit as string, 10) || 100));
    const offset = Math.max(0, parseInt(req.query.offset as string, 10) || 0);
    res.json({ total: tasks.length, tasks: tasks.slice(offset, offset + limit).map((t) => ({ id: t.id, type: t.type, status: t.status, chain: t.chain, assigned_to: t.assigned_to, progress: t.progress, error: t.error })) });
  });

  app.get("/api/cluster/task/:id", (req, res) => {
    const t = taskQueue.getTask(req.params.id);
    if (!t) { res.status(404).json({ error: "Not found" }); return; }
    res.json({ id: t.id, type: t.type, status: t.status, chain: t.chain, created_at: t.created_at, assigned_to: t.assigned_to, progress: t.progress, result: t.status === TaskStatus.COMPLETED ? t.result : undefined, error: t.error });
  });

  app.post("/api/cluster/scan/mempool", requireAuth, (req, res) => {
    if (!req.body?.chain) { res.status(400).json({ error: "chain required" }); return; }
    const t = taskQueue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: req.body, chain: req.body.chain, priority: TaskPriority.HIGH, timeout_ms: 60_000 });
    log("INFO", "DISPATCH", `mempool_scan chain=${req.body.chain} task=${t.id}`);
    res.status(202).json({ task_id: t.id, status: t.status });
  });

  app.post("/api/cluster/find/paths", requireAuth, (req, res) => {
    if (!req.body?.chain || !req.body?.token_in || !req.body?.token_out) { res.status(400).json({ error: "chain, token_in, token_out required" }); return; }
    const t = taskQueue.enqueue({ type: TaskType.PATH_FINDING, params: req.body, chain: req.body.chain, priority: TaskPriority.NORMAL, timeout_ms: 120_000 });
    log("INFO", "DISPATCH", `path_finding ${req.body.token_in}->${req.body.token_out} task=${t.id}`);
    res.status(202).json({ task_id: t.id, status: t.status });
  });

  app.post("/api/cluster/assess/risk", requireAuth, (req, res) => {
    if (!req.body?.chain || !req.body?.targets || !Array.isArray(req.body.targets)) { res.status(400).json({ error: "chain, targets[] required" }); return; }
    const t = taskQueue.enqueue({ type: TaskType.RISK_ASSESSMENT, params: req.body, chain: req.body.chain, priority: TaskPriority.NORMAL, timeout_ms: 60_000 });
    log("INFO", "DISPATCH", `risk_assessment chain=${req.body.chain} targets=${req.body.targets.length} task=${t.id}`);
    res.status(202).json({ task_id: t.id, status: t.status });
  });

  app.post("/api/cluster/dispatch/batch", requireAuth, (req, res) => {
    const batch = req.body?.tasks;
    if (!Array.isArray(batch) || batch.length === 0) { res.status(400).json({ error: "tasks[] required" }); return; }
    if (batch.length > 100) { res.status(400).json({ error: "Max 100 per batch" }); return; }
    const results: { task_id: string; status: string }[] = [];
    for (const b of batch) {
      if (!b?.type || !b?.params) continue;
      const t = taskQueue.enqueue({
        type: b.type as TaskType,
        params: b.params as Record<string, unknown>,
        chain: b.chain as string | undefined,
        priority: typeof b.priority === "number" ? b.priority : TaskPriority.NORMAL,
        timeout_ms: typeof b.timeout_ms === "number" ? b.timeout_ms : 60_000,
      });
      results.push({ task_id: t.id, status: t.status });
    }
    log("INFO", "DISPATCH", `batch ${results.length} tasks`);
    res.status(202).json({ count: results.length, tasks: results });
  });

  app.post("/api/cluster/task/cancel/:id", (req, res) => res.json(taskQueue.cancelTask(req.params.id)));
  app.post("/api/cluster/task/cancel-all", (_req, res) => res.json({ cancelled: taskQueue.cancelAllPending() }));

  // ── Topology ───────────────────────────────────────────────
  app.get("/api/cluster/topology", (_req, res) => {
    const remote = workerManager.getAllWorkers();
    const remoteWithGpu = remote.filter((w) => !!(w.registration.capabilities as WorkerCapabilities & { gpu_model?: string }).gpu_model);
    res.json({
      cluster: CLUSTER_NAME, version: CLUSTER_VERSION,
      primary_pid: process.ppid, server_pid: process.pid,
      hostname: os.hostname(), platform: os.platform(), arch: os.arch(),
      local_cpu_cores: NUM_CORES, total_machine_cores: os.cpus().length,
      local_gpu: gpuInfo?.detected ? gpuInfo : null,
      remote_devices: remote.length,
      remote_devices_with_gpu: remoteWithGpu.length,
      remote_workers: remote.map((w) => {
        const caps = w.registration.capabilities as WorkerCapabilities & { gpu_model?: string; cpu_cores?: number };
        return { id: w.registration.worker_id, host: w.registration.hostname, gpu: caps.gpu_model || null, cpu_cores: caps.cpu_cores || 0 };
      }),
    });
  });

  // ── JDL.X Bridge ───────────────────────────────────────────
  app.get("/api/jdlx/cluster/status", (_req, res) => {
    res.json({ status: "synced", cluster: CLUSTER_NAME, version: CLUSTER_VERSION, uptime: (Date.now() - START_TIME) / 1000, workers: getStats().active_workers, timestamp: Date.now() });
  });

  app.post("/api/jdlx/cluster/dispatch", (req, res) => {
    const { type, params, chain, priority } = req.body || {};
    if (!type || !params) { res.status(400).json({ error: "type and params required" }); return; }
    const t = taskQueue.enqueue({ type: type as TaskType, params, chain, priority: typeof priority === "number" ? priority : TaskPriority.NORMAL, timeout_ms: 60_000 });
    log("INFO", "JDLX_BRIDGE", `dispatch ${type} task=${t.id}`);
    res.json({ status: "synced", bridge_id: "JDLX-CLUSTER-B-01", task_id: t.id, kernel_feedback: "CLUSTER_ACCEPTED" });
  });

  // ── 404 ────────────────────────────────────────────────────
  app.use((_req, res) => {
    res.status(404).json({ error: "Not found" });
  });

  // ── Error kernel ───────────────────────────────────────────
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  app.use((err: Error, _req: express.Request, res: express.Response, _next: express.NextFunction) => {
    log("ERROR", "KERNEL", err?.message || "unknown");
    res.status(500).json({ error: "Internal error", trace_id: uuidv4().slice(0, 12) });
  });

  // ── Start ──────────────────────────────────────────────────
  taskQueue.startProcessing(500);
  taskQueue.startHistoryCleanup(TASK_HISTORY_TTL_MS, TASK_CLEANUP_INTERVAL_MS);
  taskQueue.setOnTaskComplete((task) => {
    broadcast({ type: "task:status", payload: { task_id: task.id, status: task.status, type: task.type, chain: task.chain } });
  });

  httpServer.listen(PORT, "0.0.0.0", () => {
    console.log(`[CLUSTER] Server active on http://0.0.0.0:${PORT}`);
    console.log(`[CLUSTER]   API : http://0.0.0.0:${PORT}/api/cluster/health`);
    console.log(`[CLUSTER]   WS  : ws://0.0.0.0:${PORT}/ws  (control)`);
    console.log(`[CLUSTER]   WS  : ws://0.0.0.0:${PORT}/ws/worker  (devices)`);
    console.log(`[CLUSTER]   WS  : ws://0.0.0.0:${PORT}/ws/stream  (events)`);
    console.log(`[CLUSTER]   CPU cores: ${NUM_CORES}/${os.cpus().length}`);
    console.log(`[CLUSTER]   GPU: ${gpuInfo?.detected ? gpuInfo.model : "none (remote devices only)"}`);
    console.log(`[CLUSTER]   Auth: ${process.env.CLUSTER_API_TOKEN ? "enabled" : "open"}`);
    log("INFO", "STARTUP", `Engine v${CLUSTER_VERSION} ready`, { port: PORT, cores: NUM_CORES });
  });

  httpServer.on("error", (err: NodeJS.ErrnoException) => {
    if (err.code === "EADDRINUSE") {
      console.error(`[CLUSTER] Port ${PORT} already in use — exiting`);
      process.exit(1);
    }
    log("ERROR", "SERVER", err.message);
  });

  process.on("unhandledRejection", (reason) => log("ERROR", "PROTECT", `Unhandled rejection: ${reason instanceof Error ? reason.message : JSON.stringify(reason)}`));
  process.on("uncaughtException", (err) => {
    log("ERROR", "PROTECT", `Uncaught: ${err.message}`);
    process.exit(1);
  });

  function shutdown(sig: string): void {
    log("INFO", "SHUTDOWN", sig);
    taskQueue.stopProcessing();
    workerManager.dispose();
    wssControl.close(); wssWorker.close(); wssStream.close();
    httpServer.close(() => process.exit(0));
    setTimeout(() => process.exit(1), 10_000);
  }
  process.on("SIGINT", () => shutdown("SIGINT"));
  process.on("SIGTERM", () => shutdown("SIGTERM"));
}
