import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { WorkerManager } from "../src/worker-manager.ts";
import { TaskStatus } from "../src/types.ts";
import type { WorkerRegistration, WorkerHeartbeat, WsMessage } from "../src/types.ts";
import WebSocket from "ws";

// ── Mock WebSocket ────────────────────────────────────────────
function createMockSocket(): WebSocket & { sent: string[]; closed: boolean } {
  const ws = Object.assign(Object.create(WebSocket.prototype), {
    readyState: 1 as number,
    sent: [] as string[],
    closed: false,
    send(data: string) { this.sent.push(data); },
    close(_code?: number, _reason?: string) { this.closed = true; this.readyState = 3; },
  });
  return ws as any;
}

function makeReg(overrides?: Partial<WorkerRegistration>): WorkerRegistration {
  return {
    worker_id: "test-worker-1",
    hostname: "test-host",
    version: "1.0.0",
    capabilities: {
      mempool_scanning: true,
      path_finding: true,
      risk_assessment: true,
      chain_support: ["ethereum"],
      max_concurrent_tasks: 4,
    },
    pid: 1234,
    started_at: new Date().toISOString(),
    ...overrides,
  };
}

function makeHeartbeat(overrides?: Partial<WorkerHeartbeat>): WorkerHeartbeat {
  return {
    worker_id: "test-worker-1",
    timestamp: new Date().toISOString(),
    cpu_load: 0.5,
    memory_usage_mb: 256,
    tasks_completed: 10,
    tasks_failed: 1,
    current_load: 0.25,
    ...overrides,
  };
}

// ── Tests ─────────────────────────────────────────────────────
describe("WorkerManager", () => {
  let mgr: WorkerManager;

  beforeEach(() => { mgr = new WorkerManager(); });
  afterEach(() => { mgr.dispose(); });

  // ── Registration ──────────────────────────────────────────
  describe("registerWorker", () => {
    it("should register a new worker", () => {
      const ws = createMockSocket();
      const state = mgr.registerWorker(ws, makeReg());

      assert.equal(state.registration.worker_id, "test-worker-1");
      assert.equal(state.connected, true);
      assert.equal(state.socket_ready, true);
      assert.deepEqual(state.current_tasks, []);
      assert.equal(state.stats.tasks_completed, 0);
    });

    it("should track registered worker count", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      assert.equal(mgr.getWorkerCount(), 1);
      assert.equal(mgr.getActiveWorkerCount(), 1);
    });

    it("should close old socket on re-registration", () => {
      const ws1 = createMockSocket();
      const ws2 = createMockSocket();
      mgr.registerWorker(ws1, makeReg());
      mgr.registerWorker(ws2, makeReg());

      assert.equal(ws1.closed, true);
      assert.equal(mgr.getWorkerCount(), 1);
    });

    it("should store worker state accessible by ID", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      const worker = mgr.getWorker("test-worker-1");
      assert.ok(worker);
      assert.equal(worker.registration.hostname, "test-host");
    });
  });

  // ── Unregistration ────────────────────────────────────────
  describe("unregisterWorker", () => {
    it("should remove worker", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());
      mgr.unregisterWorker("test-worker-1");

      assert.equal(mgr.getWorkerCount(), 0);
      assert.equal(mgr.getWorker("test-worker-1"), undefined);
    });

    it("should fire onWorkerLost with assigned tasks", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());
      mgr.assignTaskToWorker("test-worker-1", "task-1");
      mgr.assignTaskToWorker("test-worker-1", "task-2");

      let lostId: string | null = null;
      let lostTasks: string[] = [];
      mgr.setOnWorkerLost((id, tasks) => { lostId = id; lostTasks = tasks; });

      mgr.unregisterWorker("test-worker-1");

      assert.equal(lostId, "test-worker-1");
      assert.deepEqual(lostTasks, ["task-1", "task-2"]);
    });

    it("should not fire onWorkerLost if no tasks assigned", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      let called = false;
      mgr.setOnWorkerLost(() => { called = true; });

      mgr.unregisterWorker("test-worker-1");
      assert.equal(called, false);
    });

    it("should be idempotent for unknown worker", () => {
      mgr.unregisterWorker("nonexistent");
      assert.equal(mgr.getWorkerCount(), 0);
    });
  });

  // ── Heartbeat ─────────────────────────────────────────────
  describe("handleHeartbeat", () => {
    it("should update worker stats", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      const result = mgr.handleHeartbeat(makeHeartbeat({
        cpu_load: 0.8,
        memory_usage_mb: 512,
        tasks_completed: 20,
        current_load: 0.5,
      }));

      assert.equal(result, true);
      const worker = mgr.getWorker("test-worker-1")!;
      assert.equal(worker.stats.cpu_load, 0.8);
      assert.equal(worker.stats.memory_usage_mb, 512);
      assert.equal(worker.stats.tasks_completed, 20);
      assert.equal(worker.stats.current_load, 0.5);
    });

    it("should return false for unknown worker", () => {
      const result = mgr.handleHeartbeat(makeHeartbeat({ worker_id: "unknown" }));
      assert.equal(result, false);
    });
  });

  // ── Task assignment ───────────────────────────────────────
  describe("assignTaskToWorker / removeTaskFromWorker", () => {
    it("should assign and track tasks", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      assert.equal(mgr.assignTaskToWorker("test-worker-1", "t1"), true);
      assert.equal(mgr.assignTaskToWorker("test-worker-1", "t2"), true);
      assert.deepEqual(mgr.getWorkerTasks("test-worker-1"), ["t1", "t2"]);
    });

    it("should not duplicate task assignments", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      mgr.assignTaskToWorker("test-worker-1", "t1");
      mgr.assignTaskToWorker("test-worker-1", "t1");
      assert.deepEqual(mgr.getWorkerTasks("test-worker-1"), ["t1"]);
    });

    it("should remove tasks", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      mgr.assignTaskToWorker("test-worker-1", "t1");
      assert.equal(mgr.removeTaskFromWorker("test-worker-1", "t1"), true);
      assert.deepEqual(mgr.getWorkerTasks("test-worker-1"), []);
    });

    it("should return false for unknown worker", () => {
      assert.equal(mgr.assignTaskToWorker("unknown", "t1"), false);
      assert.equal(mgr.removeTaskFromWorker("unknown", "t1"), false);
    });

    it("should return false when removing non-assigned task", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());
      assert.equal(mgr.removeTaskFromWorker("test-worker-1", "nonexistent"), false);
    });
  });

  // ── Worker selection ──────────────────────────────────────
  describe("selectWorkerForTask", () => {
    it("should select worker with matching capability", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      const result = mgr.selectWorkerForTask("mempool_scanning");
      assert.ok(result);
      assert.equal(result.workerId, "test-worker-1");
    });

    it("should return null if no worker has capability", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg({ capabilities: {
        mempool_scanning: false, path_finding: false, risk_assessment: false,
        chain_support: [], max_concurrent_tasks: 4,
      }}));

      assert.equal(mgr.selectWorkerForTask("mempool_scanning"), null);
    });

    it("should respect chain support filter", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg({ capabilities: {
        mempool_scanning: true, path_finding: false, risk_assessment: false,
        chain_support: ["ethereum"], max_concurrent_tasks: 4,
      }}));

      assert.ok(mgr.selectWorkerForTask("mempool_scanning", "ethereum"));
      assert.equal(mgr.selectWorkerForTask("mempool_scanning", "solana"), null);
    });

    it("should skip worker if at max capacity", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg({ capabilities: {
        mempool_scanning: true, path_finding: false, risk_assessment: false,
        chain_support: [], max_concurrent_tasks: 1,
      }}));
      mgr.assignTaskToWorker("test-worker-1", "t1");

      assert.equal(mgr.selectWorkerForTask("mempool_scanning"), null);
    });

    it("should skip worker with load >= 0.9", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());
      mgr.handleHeartbeat(makeHeartbeat({ current_load: 0.95 }));

      assert.equal(mgr.selectWorkerForTask("mempool_scanning"), null);
    });

    it("should select lowest-loaded worker", () => {
      const ws1 = createMockSocket();
      const ws2 = createMockSocket();
      mgr.registerWorker(ws1, makeReg({ worker_id: "w1" }));
      mgr.registerWorker(ws2, makeReg({ worker_id: "w2" }));
      mgr.handleHeartbeat(makeHeartbeat({ worker_id: "w1", current_load: 0.8 }));
      mgr.handleHeartbeat(makeHeartbeat({ worker_id: "w2", current_load: 0.2 }));

      const result = mgr.selectWorkerForTask("mempool_scanning");
      assert.ok(result);
      assert.equal(result.workerId, "w2");
    });
  });

  // ── Socket close ──────────────────────────────────────────
  describe("handleSocketClose", () => {
    it("should mark worker disconnected", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      const id = mgr.handleSocketClose(ws as any);
      assert.equal(id, "test-worker-1");

      const worker = mgr.getWorker("test-worker-1")!;
      assert.equal(worker.connected, false);
    });

    it("should return null for unknown socket", () => {
      const ws = createMockSocket();
      assert.equal(mgr.handleSocketClose(ws as any), null);
    });
  });

  // ── Messaging ─────────────────────────────────────────────
  describe("sendToWorker", () => {
    it("should send JSON message to worker", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());

      const msg: WsMessage = { type: "task:assign", payload: { task_id: "t1" }, timestamp: new Date().toISOString() };
      const result = mgr.sendToWorker("test-worker-1", msg);

      assert.equal(result, true);
      assert.equal(ws.sent.length, 1);
      const parsed = JSON.parse(ws.sent[0]);
      assert.equal(parsed.type, "task:assign");
    });

    it("should return false for unknown worker", () => {
      const msg: WsMessage = { type: "test", payload: {}, timestamp: new Date().toISOString() };
      assert.equal(mgr.sendToWorker("unknown", msg), false);
    });

    it("should return false for closed socket", () => {
      const ws = createMockSocket();
      ws.readyState = WebSocket.CLOSED;
      mgr.registerWorker(ws, makeReg());

      const msg: WsMessage = { type: "test", payload: {}, timestamp: new Date().toISOString() };
      assert.equal(mgr.sendToWorker("test-worker-1", msg), false);
    });
  });

  describe("broadcastToWorkers", () => {
    it("should send to all connected workers", () => {
      const ws1 = createMockSocket();
      const ws2 = createMockSocket();
      mgr.registerWorker(ws1, makeReg({ worker_id: "w1" }));
      mgr.registerWorker(ws2, makeReg({ worker_id: "w2" }));

      const msg: WsMessage = { type: "broadcast", payload: {}, timestamp: new Date().toISOString() };
      const count = mgr.broadcastToWorkers(msg);

      assert.equal(count, 2);
      assert.equal(ws1.sent.length, 1);
      assert.equal(ws2.sent.length, 1);
    });

    it("should exclude specified worker", () => {
      const ws1 = createMockSocket();
      const ws2 = createMockSocket();
      mgr.registerWorker(ws1, makeReg({ worker_id: "w1" }));
      mgr.registerWorker(ws2, makeReg({ worker_id: "w2" }));

      const msg: WsMessage = { type: "broadcast", payload: {}, timestamp: new Date().toISOString() };
      const count = mgr.broadcastToWorkers(msg, "w1");

      assert.equal(count, 1);
      assert.equal(ws1.sent.length, 0);
      assert.equal(ws2.sent.length, 1);
    });
  });

  // ── Average load ──────────────────────────────────────────
  describe("getAverageLoad", () => {
    it("should return 0 for no workers", () => {
      assert.equal(mgr.getAverageLoad(), 0);
    });

    it("should compute average across connected workers", () => {
      const ws1 = createMockSocket();
      const ws2 = createMockSocket();
      mgr.registerWorker(ws1, makeReg({ worker_id: "w1" }));
      mgr.registerWorker(ws2, makeReg({ worker_id: "w2" }));
      mgr.handleHeartbeat(makeHeartbeat({ worker_id: "w1", current_load: 0.6 }));
      mgr.handleHeartbeat(makeHeartbeat({ worker_id: "w2", current_load: 0.4 }));

      assert.equal(mgr.getAverageLoad(), 0.5);
    });
  });

  // ── Dispose ───────────────────────────────────────────────
  describe("dispose", () => {
    it("should clean up all workers and sockets", () => {
      const ws = createMockSocket();
      mgr.registerWorker(ws, makeReg());
      mgr.dispose();

      assert.equal(mgr.getWorkerCount(), 0);
      assert.equal(ws.closed, true);
    });
  });
});
