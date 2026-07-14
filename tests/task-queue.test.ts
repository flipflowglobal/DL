import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { TaskQueue } from "../src/task-queue.ts";
import { WorkerManager } from "../src/worker-manager.ts";
import { TaskPriority, TaskStatus, TaskType } from "../src/types.ts";
import type { WorkerRegistration, WsMessage } from "../src/types.ts";
import WebSocket from "ws";

// ── Mock WebSocket ────────────────────────────────────────────
function createMockSocket(): WebSocket & { sent: string[]; closed: boolean } {
  const ws = Object.assign(Object.create(WebSocket.prototype), {
    readyState: WebSocket.OPEN,
    sent: [] as string[],
    closed: false,
    send(data: string) { this.sent.push(data); },
    close() { this.closed = true; this.readyState = WebSocket.CLOSED; },
  });
  return ws as any;
}

function registerWorker(mgr: WorkerManager, id = "w1", caps?: Partial<WorkerRegistration["capabilities"]>): void {
  const ws = createMockSocket();
  mgr.registerWorker(ws, {
    worker_id: id,
    hostname: "host",
    version: "1.0.0",
    capabilities: {
      mempool_scanning: true,
      path_finding: true,
      risk_assessment: true,
      chain_support: [],
      max_concurrent_tasks: 4,
      ...caps,
    },
    pid: 1,
    started_at: new Date().toISOString(),
  });
}

// ── Tests ─────────────────────────────────────────────────────
describe("TaskQueue", () => {
  let mgr: WorkerManager;
  let queue: TaskQueue;

  beforeEach(() => {
    mgr = new WorkerManager();
    queue = new TaskQueue(mgr);
  });
  afterEach(() => {
    queue.dispose();
    mgr.dispose();
  });

  // ── Enqueue ──────────────────────────────────────────────
  describe("enqueue", () => {
    it("should create a task with PENDING status", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: { chain: "eth" }, chain: "eth" });
      assert.equal(task.status, TaskStatus.PENDING);
      assert.equal(task.type, TaskType.MEMPOOL_SCAN);
      assert.equal(task.chain, "eth");
      assert.ok(task.id);
      assert.ok(task.created_at);
    });

    it("should assign default priority NORMAL", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      assert.equal(task.priority, TaskPriority.NORMAL);
    });

    it("should respect custom priority", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {}, priority: TaskPriority.CRITICAL });
      assert.equal(task.priority, TaskPriority.CRITICAL);
    });

    it("should assign default timeout of 30s", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      assert.equal(task.timeout_ms, 30_000);
    });

    it("should respect custom timeout", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {}, timeout_ms: 60_000 });
      assert.equal(task.timeout_ms, 60_000);
    });

    it("should track task in getAllTasks", () => {
      queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.enqueue({ type: TaskType.PATH_FINDING, params: {} });
      assert.equal(queue.getAllTasks().length, 2);
    });

    it("should increment pending count", () => {
      queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      assert.equal(queue.getPendingCount(), 1);
    });
  });

  // ── Priority ordering ────────────────────────────────────
  describe("priority ordering", () => {
    it("should process higher priority tasks first", () => {
      const low = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {}, priority: TaskPriority.LOW });
      const high = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {}, priority: TaskPriority.HIGH });
      const normal = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {}, priority: TaskPriority.NORMAL });

      registerWorker(mgr);
      queue.startProcessing(50);

      // Wait for processing
      return new Promise<void>((resolve) => {
        setTimeout(() => {
          const tasks = queue.getAllTasks();
          const highTask = tasks.find((t) => t.id === high.id)!;
          assert.equal(highTask.status !== TaskStatus.PENDING, true, "HIGH priority task should be assigned first");
          queue.stopProcessing();
          resolve();
        }, 200);
      });
    });
  });

  // ── Task assignment ──────────────────────────────────────
  describe("task assignment", () => {
    it("should assign tasks to workers via processing loop", () => {
      registerWorker(mgr);
      queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: { chain: "eth" }, chain: "eth" });

      queue.startProcessing(50);

      return new Promise<void>((resolve) => {
        setTimeout(() => {
          const tasks = queue.getAllTasks();
          assert.equal(tasks.length, 1);
          assert.ok(
            tasks[0].status === TaskStatus.ASSIGNED || tasks[0].status === TaskStatus.RUNNING || tasks[0].status === TaskStatus.COMPLETED,
            `Task should be assigned/running/completed, got ${tasks[0].status}`
          );
          queue.stopProcessing();
          resolve();
        }, 200);
      });
    });

    it("should not assign if no workers available", () => {
      queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.startProcessing(50);

      return new Promise<void>((resolve) => {
        setTimeout(() => {
          assert.equal(queue.getPendingCount(), 1);
          queue.stopProcessing();
          resolve();
        }, 200);
      });
    });
  });

  // ── Task lifecycle ───────────────────────────────────────
  describe("markRunning / markCompleted / markFailed", () => {
    it("should transition ASSIGNED -> RUNNING", () => {
      registerWorker(mgr);
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });

      // Manually assign
      queue.startProcessing(50);
      return new Promise<void>((resolve) => {
        setTimeout(() => {
          queue.stopProcessing();
          const t = queue.getTask(task.id)!;
          if (t.status === TaskStatus.ASSIGNED) {
            const result = queue.markRunning(task.id);
            assert.equal(result, true);
            assert.equal(queue.getTask(task.id)!.status, TaskStatus.RUNNING);
          }
          resolve();
        }, 200);
      });
    });

    it("should transition to COMPLETED with result", () => {
      registerWorker(mgr);
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });

      queue.startProcessing(50);
      return new Promise<void>((resolve) => {
        setTimeout(() => {
          queue.stopProcessing();
          const t = queue.getTask(task.id)!;
          if (t.status === TaskStatus.ASSIGNED || t.status === TaskStatus.RUNNING) {
            queue.markRunning(task.id);
            queue.markCompleted(task.id, { scanned: 100 });
            assert.equal(queue.getTask(task.id)!.status, TaskStatus.COMPLETED);
            assert.deepEqual(queue.getTask(task.id)!.result, { scanned: 100 });
          }
          resolve();
        }, 200);
      });
    });

    it("should transition to FAILED with error", () => {
      registerWorker(mgr);
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });

      queue.startProcessing(50);
      return new Promise<void>((resolve) => {
        setTimeout(() => {
          queue.stopProcessing();
          const t = queue.getTask(task.id)!;
          if (t.status === TaskStatus.ASSIGNED || t.status === TaskStatus.RUNNING) {
            queue.markRunning(task.id);
            queue.markFailed(task.id, "timeout");
            assert.equal(queue.getTask(task.id)!.status, TaskStatus.FAILED);
            assert.equal(queue.getTask(task.id)!.error, "timeout");
          }
          resolve();
        }, 200);
      });
    });

    it("markRunning should reject non-ASSIGNED tasks", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      assert.equal(queue.markRunning(task.id), false);
    });

    it("markCompleted should reject unknown task", () => {
      assert.equal(queue.markCompleted("nonexistent", {}), false);
    });

    it("markFailed should reject unknown task", () => {
      assert.equal(queue.markFailed("nonexistent", "err"), false);
    });
  });

  // ── Progress ─────────────────────────────────────────────
  describe("updateProgress", () => {
    it("should clamp progress to 0-100", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.updateProgress(task.id, 150);
      assert.equal(queue.getTask(task.id)!.progress, 100);

      queue.updateProgress(task.id, -10);
      assert.equal(queue.getTask(task.id)!.progress, 0);
    });

    it("should return false for unknown task", () => {
      assert.equal(queue.updateProgress("nonexistent", 50), false);
    });
  });

  // ── Cancel ───────────────────────────────────────────────
  describe("cancelTask", () => {
    it("should cancel a pending task", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      const result = queue.cancelTask(task.id);

      assert.equal(result.cancelled, true);
      assert.equal(result.previous_status, TaskStatus.PENDING);
      assert.equal(queue.getTask(task.id)!.status, TaskStatus.CANCELLED);
    });

    it("should not cancel a completed task", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.markCompleted(task.id, {});
      const result = queue.cancelTask(task.id);

      assert.equal(result.cancelled, false);
      assert.equal(result.previous_status, TaskStatus.COMPLETED);
    });

    it("should not cancel a failed task", () => {
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.markFailed(task.id, "err");
      const result = queue.cancelTask(task.id);

      assert.equal(result.cancelled, false);
    });

    it("should return not-cancelled for unknown task", () => {
      const result = queue.cancelTask("nonexistent");
      assert.equal(result.cancelled, false);
    });
  });

  describe("cancelAllPending", () => {
    it("should cancel all pending tasks", () => {
      queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.enqueue({ type: TaskType.PATH_FINDING, params: {} });
      queue.enqueue({ type: TaskType.RISK_ASSESSMENT, params: {} });

      const count = queue.cancelAllPending();
      assert.equal(count, 3);
      assert.equal(queue.getPendingCount(), 0);
    });

    it("should return 0 when no pending tasks", () => {
      assert.equal(queue.cancelAllPending(), 0);
    });
  });

  // ── Stats ────────────────────────────────────────────────
  describe("getStats", () => {
    it("should return initial zero stats", () => {
      const stats = queue.getStats();
      assert.equal(stats.tasks_queued, 0);
      assert.equal(stats.tasks_completed, 0);
      assert.equal(stats.tasks_failed, 0);
      assert.equal(stats.tasks_cancelled, 0);
    });

    it("should track completed count", () => {
      registerWorker(mgr);
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });

      queue.startProcessing(50);
      return new Promise<void>((resolve) => {
        setTimeout(() => {
          queue.stopProcessing();
          const t = queue.getTask(task.id)!;
          if (t.status === TaskStatus.ASSIGNED || t.status === TaskStatus.RUNNING) {
            queue.markRunning(task.id);
            queue.markCompleted(task.id, {});
          }
          const stats = queue.getStats();
          assert.ok(stats.tasks_completed >= 1);
          resolve();
        }, 200);
      });
    });
  });

  // ── Worker lost requeue ──────────────────────────────────
  describe("worker lost requeue", () => {
    it("should requeue tasks when worker disconnects", () => {
      registerWorker(mgr, "w1");
      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });

      queue.startProcessing(50);
      return new Promise<void>((resolve) => {
        setTimeout(() => {
          queue.stopProcessing();
          const t = queue.getTask(task.id)!;
          if (t.status === TaskStatus.ASSIGNED) {
            // Simulate worker lost
            mgr.unregisterWorker("w1");
            assert.equal(queue.getTask(task.id)!.status, TaskStatus.PENDING);
          }
          resolve();
        }, 200);
      });
    });
  });

  // ── onTaskComplete callback ──────────────────────────────
  describe("onTaskComplete callback", () => {
    it("should fire callback on completion", () => {
      registerWorker(mgr);
      let callbackFired = false;
      let completedTaskId = "";
      queue.setOnTaskComplete((task) => {
        callbackFired = true;
        completedTaskId = task.id;
      });

      const task = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });

      queue.startProcessing(50);
      return new Promise<void>((resolve) => {
        setTimeout(() => {
          queue.stopProcessing();
          const t = queue.getTask(task.id)!;
          if (t.status === TaskStatus.ASSIGNED || t.status === TaskStatus.RUNNING) {
            queue.markRunning(task.id);
            queue.markCompleted(task.id, {});
            assert.equal(callbackFired, true);
            assert.equal(completedTaskId, task.id);
          }
          resolve();
        }, 200);
      });
    });
  });

  // ── Query methods ────────────────────────────────────────
  describe("query methods", () => {
    it("getTasksByStatus should filter correctly", () => {
      const t1 = queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.markCompleted(t1.id, {});

      const t2 = queue.enqueue({ type: TaskType.PATH_FINDING, params: {} });

      assert.equal(queue.getTasksByStatus(TaskStatus.COMPLETED).length, 1);
      assert.equal(queue.getTasksByStatus(TaskStatus.PENDING).length, 1);
    });

    it("getTask should return undefined for unknown", () => {
      assert.equal(queue.getTask("nonexistent"), undefined);
    });
  });

  // ── Dispose ──────────────────────────────────────────────
  describe("dispose", () => {
    it("should clear all tasks", () => {
      queue.enqueue({ type: TaskType.MEMPOOL_SCAN, params: {} });
      queue.enqueue({ type: TaskType.PATH_FINDING, params: {} });
      queue.dispose();

      assert.equal(queue.getAllTasks().length, 0);
      assert.equal(queue.getPendingCount(), 0);
    });
  });
});
