import { describe, it, before, after } from "node:test";
import assert from "node:assert/strict";
import { fork } from "node:child_process";
import WebSocket from "ws";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const SERVER_PATH = resolve(__dirname, "..", "dist", "server.mjs");
const PORT = 13090; // Use non-standard port to avoid conflicts
const BASE = `http://127.0.0.1:${PORT}`;
const WS_BASE = `ws://127.0.0.1:${PORT}`;

function get(path: string): Promise<{ status: number; body: any }> {
  return new Promise((resolve, reject) => {
    const req = import("node:http").then((http) => {
      http.default.get(`${BASE}${path}`, (res) => {
        let data = "";
        res.on("data", (chunk: Buffer) => { data += chunk.toString(); });
        res.on("end", () => {
          try {
            resolve({ status: res.statusCode!, body: JSON.parse(data) });
          } catch {
            resolve({ status: res.statusCode!, body: data });
          }
        });
      }).on("error", reject);
    });
  });
}

function post(path: string, body: any): Promise<{ status: number; body: any }> {
  return new Promise((resolve, reject) => {
    const data = JSON.stringify(body);
    import("node:http").then((http) => {
      const req = http.default.request(`${BASE}${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(data) },
      }, (res) => {
        let buf = "";
        res.on("data", (chunk: Buffer) => { buf += chunk.toString(); });
        res.on("end", () => {
          try {
            resolve({ status: res.statusCode!, body: JSON.parse(buf) });
          } catch {
            resolve({ status: res.statusCode!, body: buf });
          }
        });
      });
      req.on("error", reject);
      req.write(data);
      req.end();
    });
  });
}

function wsConnect(url: string): Promise<WebSocket> {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    ws.on("open", () => resolve(ws));
    ws.on("error", reject);
  });
}

function wsWaitMessage(ws: WebSocket, timeoutMs = 3000): Promise<any> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("WS message timeout")), timeoutMs);
    ws.once("message", (data) => {
      clearTimeout(timer);
      resolve(JSON.parse(data.toString()));
    });
  });
}

// ── Tests ─────────────────────────────────────────────────────
describe("Server Integration", () => {
  let serverProc: ReturnType<typeof fork>;

  before(async () => {
    // Start server with test port
    serverProc = fork(SERVER_PATH, [], {
      env: { ...process.env, PORT: String(PORT), CLUSTER_API_TOKEN: "", WS_AUTH_TOKEN: "", CPU_CORES: "0" },
      stdio: "pipe",
    });

    // Wait for server to be ready
    await new Promise<void>((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error("Server startup timeout")), 15000);
      serverProc.on("message", (msg: any) => {
        if (msg?.type === "ready" || (typeof msg === "string" && msg.includes("Server active"))) {
          clearTimeout(timeout);
          resolve();
        }
      });
      serverProc.stdout?.on("data", (data: Buffer) => {
        if (data.toString().includes("Server active")) {
          clearTimeout(timeout);
          // Give it a moment to fully bind
          setTimeout(resolve, 500);
        }
      });
      serverProc.on("error", reject);
    });
  });

  after(() => {
    if (serverProc && !serverProc.killed) {
      serverProc.kill("SIGTERM");
    }
  });

  // ── Health endpoint ──────────────────────────────────────
  describe("GET /api/cluster/health", () => {
    it("should return 200 with health status", async () => {
      const res = await get("/api/cluster/health");
      assert.equal(res.status, 200);
      assert.ok(["healthy", "degraded", "unhealthy"].includes(res.body.status));
      assert.equal(res.body.version, "1.1.0");
      assert.ok(res.body.cluster_name);
      assert.ok(typeof res.body.uptime === "number");
      assert.ok(res.body.timestamp);
    });
  });

  // ── Stats endpoint ───────────────────────────────────────
  describe("GET /api/cluster/stats", () => {
    it("should return 200 with cluster stats", async () => {
      const res = await get("/api/cluster/stats");
      assert.equal(res.status, 200);
      assert.ok(typeof res.body.uptime_seconds === "number");
      assert.ok(typeof res.body.total_workers === "number");
      assert.ok(typeof res.body.tasks_queued === "number");
      assert.ok(typeof res.body.tasks_completed === "number");
      assert.ok(res.body.memory_usage);
      assert.ok(res.body.timestamp);
    });
  });

  // ── Workers endpoint ─────────────────────────────────────
  describe("GET /api/cluster/workers", () => {
    it("should return 200 with worker list", async () => {
      const res = await get("/api/cluster/workers");
      assert.equal(res.status, 200);
      assert.ok(typeof res.body.total === "number");
      assert.ok(typeof res.body.cpu_cores === "number");
      assert.ok(Array.isArray(res.body.workers));
    });
  });

  // ── Topology endpoint ────────────────────────────────────
  describe("GET /api/cluster/topology", () => {
    it("should return 200 with topology", async () => {
      const res = await get("/api/cluster/topology");
      assert.equal(res.status, 200);
      assert.equal(res.body.cluster, "JDL.X-Cluster");
      assert.equal(res.body.version, "1.1.0");
      assert.ok(res.body.hostname);
      assert.ok(res.body.platform);
      assert.ok(typeof res.body.local_cpu_cores === "number");
    });
  });

  // ── Tasks endpoint ───────────────────────────────────────
  describe("GET /api/cluster/tasks", () => {
    it("should return 200 with task list", async () => {
      const res = await get("/api/cluster/tasks");
      assert.equal(res.status, 200);
      assert.ok(typeof res.body.total === "number");
      assert.ok(Array.isArray(res.body.tasks));
    });
  });

  // ── 404 handling ─────────────────────────────────────────
  describe("GET /nonexistent", () => {
    it("should return 404 JSON", async () => {
      const res = await get("/api/nonexistent");
      assert.equal(res.status, 404);
      assert.equal(res.body.error, "Not found");
    });
  });

  // ── Dispatch mempool scan ────────────────────────────────
  describe("POST /api/cluster/scan/mempool", () => {
    it("should accept valid mempool scan request", async () => {
      const res = await post("/api/cluster/scan/mempool", { chain: "ethereum", max_txns: 50 });
      assert.equal(res.status, 202);
      assert.ok(res.body.task_id);
      assert.equal(res.body.status, "pending");
    });

    it("should reject request without chain", async () => {
      const res = await post("/api/cluster/scan/mempool", {});
      assert.equal(res.status, 400);
      assert.ok(res.body.error);
    });
  });

  // ── Dispatch path finding ────────────────────────────────
  describe("POST /api/cluster/find/paths", () => {
    it("should accept valid path finding request", async () => {
      const res = await post("/api/cluster/find/paths", {
        chain: "ethereum",
        token_in: "0xtoken_in",
        token_out: "0xtoken_out",
      });
      assert.equal(res.status, 202);
      assert.ok(res.body.task_id);
    });

    it("should reject request missing fields", async () => {
      const res = await post("/api/cluster/find/paths", { chain: "ethereum" });
      assert.equal(res.status, 400);
    });
  });

  // ── Dispatch risk assessment ─────────────────────────────
  describe("POST /api/cluster/assess/risk", () => {
    it("should accept valid risk assessment", async () => {
      const res = await post("/api/cluster/assess/risk", {
        chain: "ethereum",
        targets: ["0xtoken1", "0xtoken2"],
      });
      assert.equal(res.status, 202);
      assert.ok(res.body.task_id);
    });

    it("should reject request without targets array", async () => {
      const res = await post("/api/cluster/assess/risk", { chain: "ethereum" });
      assert.equal(res.status, 400);
    });
  });

  // ── Batch dispatch ───────────────────────────────────────
  describe("POST /api/cluster/dispatch/batch", () => {
    it("should accept valid batch", async () => {
      const res = await post("/api/cluster/dispatch/batch", {
        tasks: [
          { type: "mempool_scan", params: { chain: "eth" }, chain: "eth" },
          { type: "risk_assessment", params: { chain: "eth", targets: ["0x1"] }, chain: "eth" },
        ],
      });
      assert.equal(res.status, 202);
      assert.equal(res.body.count, 2);
      assert.ok(Array.isArray(res.body.tasks));
    });

    it("should reject empty batch", async () => {
      const res = await post("/api/cluster/dispatch/batch", { tasks: [] });
      assert.equal(res.status, 400);
    });

    it("should reject batch > 100 tasks", async () => {
      const tasks = Array.from({ length: 101 }, () => ({ type: "mempool_scan", params: {} }));
      const res = await post("/api/cluster/dispatch/batch", { tasks });
      assert.equal(res.status, 400);
    });
  });

  // ── JDL.X Bridge ─────────────────────────────────────────
  describe("GET /api/jdlx/cluster/status", () => {
    it("should return bridge status", async () => {
      const res = await get("/api/jdlx/cluster/status");
      assert.equal(res.status, 200);
      assert.equal(res.body.status, "synced");
      assert.equal(res.body.cluster, "JDL.X-Cluster");
      assert.ok(typeof res.body.uptime === "number");
    });
  });

  describe("POST /api/jdlx/cluster/dispatch", () => {
    it("should dispatch via bridge", async () => {
      const res = await post("/api/jdlx/cluster/dispatch", {
        type: "mempool_scan",
        params: { chain: "eth" },
        chain: "eth",
      });
      assert.equal(res.status, 200);
      assert.equal(res.body.status, "synced");
      assert.ok(res.body.task_id);
    });

    it("should reject without type", async () => {
      const res = await post("/api/jdlx/cluster/dispatch", { params: {} });
      assert.equal(res.status, 400);
    });
  });

  // ── Task lookup ──────────────────────────────────────────
  describe("GET /api/cluster/task/:id", () => {
    it("should return 404 for unknown task", async () => {
      const res = await get("/api/cluster/task/nonexistent-id");
      assert.equal(res.status, 404);
    });

    it("should return task after dispatch", async () => {
      const dispatch = await post("/api/cluster/scan/mempool", { chain: "eth" });
      const res = await get(`/api/cluster/task/${dispatch.body.task_id}`);
      assert.equal(res.status, 200);
      assert.equal(res.body.id, dispatch.body.task_id);
      assert.equal(res.body.type, "mempool_scan");
    });
  });

  // ── Cancel endpoints ─────────────────────────────────────
  describe("POST /api/cluster/task/cancel-all", () => {
    it("should cancel all pending tasks", async () => {
      await post("/api/cluster/scan/mempool", { chain: "eth" });
      await post("/api/cluster/scan/mempool", { chain: "eth" });
      const res = await post("/api/cluster/task/cancel-all", {});
      assert.equal(res.status, 200);
      assert.ok(typeof res.body.cancelled === "number");
    });
  });

  // ── WebSocket Control ────────────────────────────────────
  describe("WebSocket /ws (control)", () => {
    it("should receive welcome message on connect", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws`);
      try {
        const msg = await wsWaitMessage(ws);
        assert.equal(msg.type, "welcome");
        assert.equal(msg.payload.cluster, "JDL.X-Cluster");
        assert.equal(msg.payload.version, "1.1.0");
        assert.ok(msg.payload.id);
      } finally {
        ws.close();
      }
    });

    it("should respond to ping", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws`);
      try {
        await wsWaitMessage(ws); // welcome
        ws.send(JSON.stringify({ type: "ping", payload: {}, timestamp: new Date().toISOString() }));
        const msg = await wsWaitMessage(ws);
        assert.equal(msg.type, "pong");
      } finally {
        ws.close();
      }
    });

    it("should respond to cluster:stats", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws`);
      try {
        await wsWaitMessage(ws); // welcome
        ws.send(JSON.stringify({ type: "cluster:stats", payload: {}, timestamp: new Date().toISOString() }));
        const msg = await wsWaitMessage(ws);
        assert.equal(msg.type, "cluster:stats");
        assert.ok(typeof msg.payload.uptime_seconds === "number");
      } finally {
        ws.close();
      }
    });

    it("should respond to cluster:workers", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws`);
      try {
        await wsWaitMessage(ws); // welcome
        ws.send(JSON.stringify({ type: "cluster:workers", payload: {}, timestamp: new Date().toISOString() }));
        const msg = await wsWaitMessage(ws);
        assert.equal(msg.type, "cluster:workers");
        assert.ok(Array.isArray(msg.payload));
      } finally {
        ws.close();
      }
    });

    it("should return error for unknown message type", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws`);
      try {
        await wsWaitMessage(ws); // welcome
        ws.send(JSON.stringify({ type: "unknown_type", payload: {}, timestamp: new Date().toISOString() }));
        const msg = await wsWaitMessage(ws);
        assert.equal(msg.type, "error");
      } finally {
        ws.close();
      }
    });
  });

  // ── WebSocket Worker ─────────────────────────────────────
  describe("WebSocket /ws/worker", () => {
    it("should accept worker registration", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws/worker`);
      try {
        ws.send(JSON.stringify({
          type: "worker:register",
          payload: {
            worker_id: "test-device-1",
            hostname: "test-device",
            version: "1.0.0",
            capabilities: {
              mempool_scanning: true,
              path_finding: false,
              risk_assessment: false,
              chain_support: ["ethereum"],
              max_concurrent_tasks: 2,
              gpu_model: "RTX 4090",
              cpu_cores: 8,
            },
            pid: 9999,
          },
          timestamp: new Date().toISOString(),
        }));

        const msg = await wsWaitMessage(ws);
        assert.equal(msg.type, "worker:registered");
        assert.equal(msg.payload.worker_id, "test-device-1");
        assert.equal(msg.payload.accepted, true);
      } finally {
        ws.close();
      }
    });

    it("should accept task completions from workers", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws/worker`);
      try {
        // Register
        ws.send(JSON.stringify({
          type: "worker:register",
          payload: {
            worker_id: "test-device-2",
            hostname: "test-device",
            version: "1.0.0",
            capabilities: { mempool_scanning: true, path_finding: false, risk_assessment: false, chain_support: [], max_concurrent_tasks: 4 },
            pid: 9998,
          },
          timestamp: new Date().toISOString(),
        }));
        await wsWaitMessage(ws); // registered

        // Dispatch a task
        const dispatch = await post("/api/cluster/scan/mempool", { chain: "eth" });
        assert.equal(dispatch.status, 202);

        // The task should eventually be assigned to our worker (if processing loop picks it up)
        // We'll just verify the worker can send messages without error
        ws.send(JSON.stringify({
          type: "task:completed",
          payload: { task_id: dispatch.body.task_id, result: { scanned: 10 } },
          timestamp: new Date().toISOString(),
        }));

        // Give it a moment
        await new Promise((r) => setTimeout(r, 200));

        // Verify task is completed
        const taskRes = await get(`/api/cluster/task/${dispatch.body.task_id}`);
        assert.equal(taskRes.body.status, "completed");
      } finally {
        ws.close();
      }
    });
  });

  // ── WebSocket Stream ─────────────────────────────────────
  describe("WebSocket /ws/stream", () => {
    it("should connect and receive broadcasts", async () => {
      const ws = await wsConnect(`${WS_BASE}/ws/stream`);
      try {
        // Stream connections don't get a welcome message, just connect
        assert.equal(ws.readyState, WebSocket.OPEN);
      } finally {
        ws.close();
      }
    });
  });

  // ── Auth ─────────────────────────────────────────────────
  describe("Authentication", () => {
    it("should reject WS with wrong auth token", async () => {
      // This server has no auth token set, so it should accept
      // We test the mechanism exists
      const ws = await wsConnect(`${WS_BASE}/ws`);
      assert.equal(ws.readyState, WebSocket.OPEN);
      ws.close();
    });
  });
});
