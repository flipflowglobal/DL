// ============================================================
// JDL.X Cluster — Distributed Task Queue
// ============================================================

import { v4 as uuidv4 } from "uuid";
import type {
  TaskId,
  Task,
  TaskInput,
  TaskType,
  WorkerId,
  CancelResult,
} from "./types.ts";
import {
  TaskPriority,
  TaskStatus,
} from "./types.ts";
import { WorkerManager } from "./worker-manager.ts";

interface QueuedTask extends Task {
  _enqueuedAt: number;
}

export class TaskQueue {
  private tasks: Map<TaskId, QueuedTask> = new Map();
  private pendingQueue: TaskId[] = []; // ordered by priority then FIFO
  private completedCount = 0;
  private failedCount = 0;
  private cancelledCount = 0;
  private totalDurationMs = 0;
  private throughputWindow: number[] = []; // timestamps of completed tasks in last 60s
  private workerManager: WorkerManager;
  private processingInterval: ReturnType<typeof setInterval> | null = null;
  private cleanupInterval: ReturnType<typeof setInterval> | null = null;
  private onTaskComplete: ((task: Task) => void) | null = null;

  constructor(workerManager: WorkerManager) {
    this.workerManager = workerManager;

    // Register worker-lost handler to requeue tasks
    this.workerManager.setOnWorkerLost((workerId: WorkerId, taskIds: TaskId[]) => {
      for (const taskId of taskIds) {
        this.handleWorkerLost(taskId, workerId);
      }
    });
  }

  // ── Lifecycle ────────────────────────────────────────────────

  setOnTaskComplete(callback: (task: Task) => void): void {
    this.onTaskComplete = callback;
  }

  startProcessing(intervalMs = 500): void {
    if (this.processingInterval) return;
    this.processingInterval = setInterval(() => {
      this.processNextBatch();
    }, intervalMs);
  }

  stopProcessing(): void {
    if (this.processingInterval) {
      clearInterval(this.processingInterval);
      this.processingInterval = null;
    }
  }

  dispose(): void {
    this.stopProcessing();
    if (this.cleanupInterval) {
      clearInterval(this.cleanupInterval);
      this.cleanupInterval = null;
    }
    this.tasks.clear();
    this.pendingQueue = [];
  }

  // ── Enqueue ──────────────────────────────────────────────────

  enqueue(input: TaskInput): Task {
    const task: QueuedTask = {
      id: uuidv4(),
      type: input.type,
      status: TaskStatus.PENDING,
      priority: input.priority ?? TaskPriority.NORMAL,
      params: input.params,
      chain: input.chain,
      created_at: new Date().toISOString(),
      timeout_ms: input.timeout_ms ?? 30_000,
      _enqueuedAt: Date.now(),
    };

    this.tasks.set(task.id, task);

    // Insert into pending queue respecting priority
    this.insertByPriority(task.id);

    console.log(
      `[TASK] Enqueued: ${task.id} (${task.type}, priority=${task.priority})`
    );

    return task;
  }

  // ── Dequeue & Assign ─────────────────────────────────────────

  private processNextBatch(): void {
    // Process up to 5 tasks per tick
    const batchSize = Math.min(5, this.pendingQueue.length);
    const toRemove: number[] = [];

    for (let i = 0; i < batchSize; i++) {
      if (i >= this.pendingQueue.length) break;
      const taskId = this.pendingQueue[i];
      const task = this.tasks.get(taskId);
      if (!task) {
        toRemove.push(i);
        continue;
      }

      const assigned = this.tryAssign(task);
      if (assigned) {
        toRemove.push(i);
      }
    }

    // Remove assigned tasks in reverse order
    for (let i = toRemove.length - 1; i >= 0; i--) {
      this.pendingQueue.splice(toRemove[i], 1);
    }
  }

  private tryAssign(task: QueuedTask): boolean {
    // Map task type to required capability
    const capMap: Record<string, "mempool_scanning" | "path_finding" | "risk_assessment"> = {
      mempool_scan: "mempool_scanning",
      path_finding: "path_finding",
      risk_assessment: "risk_assessment",
    };

    const requiredCap = capMap[task.type];
    if (!requiredCap) {
      // For custom tasks, assign to any available worker
      const selection = this.workerManager.selectWorkerForTask("mempool_scanning");
      if (!selection) return false;
      return this.assignToWorker(task, selection.workerId);
    }

    const selection = this.workerManager.selectWorkerForTask(requiredCap, task.chain);
    if (!selection) return false;

    return this.assignToWorker(task, selection.workerId);
  }

  private assignToWorker(task: QueuedTask, workerId: WorkerId): boolean {
    task.status = TaskStatus.ASSIGNED;
    task.assigned_to = workerId;
    task.assigned_at = new Date().toISOString();

    this.workerManager.assignTaskToWorker(workerId, task.id);

    // Send task to worker
    const sent = this.workerManager.sendToWorker(workerId, {
      type: "task:assign",
      payload: {
        task_id: task.id,
        type: task.type,
        params: task.params,
        chain: task.chain,
        timeout_ms: task.timeout_ms,
      },
      timestamp: new Date().toISOString(),
    });

    if (!sent) {
      // Failed to send, revert
      task.status = TaskStatus.PENDING;
      task.assigned_to = undefined;
      task.assigned_at = undefined;
      this.workerManager.removeTaskFromWorker(workerId, task.id);
      return false;
    }

    console.log(`[TASK] Assigned ${task.id} to worker ${workerId}`);
    return true;
  }

  // ── Task updates from workers ────────────────────────────────

  markRunning(taskId: TaskId): boolean {
    const task = this.tasks.get(taskId);
    if (!task || task.status !== TaskStatus.ASSIGNED) return false;
    task.status = TaskStatus.RUNNING;
    task.started_at = new Date().toISOString();
    return true;
  }

  markCompleted(taskId: TaskId, result: unknown): boolean {
    const task = this.tasks.get(taskId);
    if (!task) return false;

    const prevStatus = task.status;
    task.status = TaskStatus.COMPLETED;
    task.result = result;
    task.completed_at = new Date().toISOString();
    task.progress = 100;

    if (task.assigned_to) {
      this.workerManager.removeTaskFromWorker(task.assigned_to, taskId);
    }

    const duration = task.started_at
      ? new Date(task.completed_at).getTime() - new Date(task.started_at).getTime()
      : 0;

    this.totalDurationMs += duration;
    this.completedCount++;
    this.throughputWindow.push(Date.now());

    console.log(
      `[TASK] Completed: ${taskId} (${duration}ms, type=${task.type})`
    );

    if (this.onTaskComplete) {
      this.onTaskComplete(task);
    }

    // Clean old throughput entries
    this.pruneThroughputWindow();

    return true;
  }

  markFailed(taskId: TaskId, error: string): boolean {
    const task = this.tasks.get(taskId);
    if (!task) return false;

    task.status = TaskStatus.FAILED;
    task.error = error;
    task.completed_at = new Date().toISOString();

    if (task.assigned_to) {
      this.workerManager.removeTaskFromWorker(task.assigned_to, taskId);
    }

    this.failedCount++;
    this.pruneThroughputWindow();

    console.error(`[TASK] Failed: ${taskId} — ${error}`);

    if (this.onTaskComplete) {
      this.onTaskComplete(task);
    }

    return true;
  }

  updateProgress(taskId: TaskId, progress: number): boolean {
    const task = this.tasks.get(taskId);
    if (!task) return false;
    task.progress = Math.min(100, Math.max(0, progress));
    return true;
  }

  // ── Worker lost handling ─────────────────────────────────────

  private handleWorkerLost(taskId: TaskId, workerId: WorkerId): void {
    const task = this.tasks.get(taskId);
    if (!task) return;
    if (
      task.status === TaskStatus.COMPLETED ||
      task.status === TaskStatus.FAILED ||
      task.status === TaskStatus.CANCELLED
    ) {
      return;
    }

    console.warn(`[TASK] Worker lost, requeueing: ${taskId}`);
    task.status = TaskStatus.PENDING;
    task.assigned_to = undefined;
    task.assigned_at = undefined;

    // Re-insert with same priority
    this.insertByPriority(task.id);
  }

  // ── Cancel ───────────────────────────────────────────────────

  cancelTask(taskId: TaskId): CancelResult {
    const task = this.tasks.get(taskId);
    if (!task) {
      return { task_id: taskId, cancelled: false, previous_status: TaskStatus.COMPLETED };
    }

    const previousStatus = task.status;

    if (
      previousStatus === TaskStatus.COMPLETED ||
      previousStatus === TaskStatus.FAILED ||
      previousStatus === TaskStatus.CANCELLED
    ) {
      return { task_id: taskId, cancelled: false, previous_status: previousStatus };
    }

    // Remove from pending queue
    const pendingIdx = this.pendingQueue.indexOf(taskId);
    if (pendingIdx !== -1) {
      this.pendingQueue.splice(pendingIdx, 1);
    }

    // Notify worker if assigned
    if (task.assigned_to) {
      this.workerManager.sendToWorker(task.assigned_to, {
        type: "task:cancel",
        payload: { task_id: taskId },
        timestamp: new Date().toISOString(),
      });
      this.workerManager.removeTaskFromWorker(task.assigned_to, taskId);
    }

    task.status = TaskStatus.CANCELLED;
    task.completed_at = new Date().toISOString();
    this.cancelledCount++;

    console.log(`[TASK] Cancelled: ${taskId}`);

    return { task_id: taskId, cancelled: true, previous_status: previousStatus };
  }

  // ── Query ────────────────────────────────────────────────────

  getTask(taskId: TaskId): Task | undefined {
    return this.tasks.get(taskId);
  }

  getAllTasks(): Task[] {
    return Array.from(this.tasks.values());
  }

  getTasksByStatus(status: TaskStatus): Task[] {
    return Array.from(this.tasks.values()).filter((t) => t.status === status);
  }

  getPendingCount(): number {
    return this.pendingQueue.length;
  }

  getRunningCount(): number {
    return this.getTasksByStatus(TaskStatus.RUNNING).length;
  }

  getAssignedCount(): number {
    return this.getTasksByStatus(TaskStatus.ASSIGNED).length;
  }

  cancelAllPending(): number {
    let cancelled = 0;
    const pending = [...this.pendingQueue];
    this.pendingQueue = [];

    for (const taskId of pending) {
      const task = this.tasks.get(taskId);
      if (task) {
        task.status = TaskStatus.CANCELLED;
        task.completed_at = new Date().toISOString();
        cancelled++;
      }
    }
    this.cancelledCount += cancelled;
    if (cancelled > 0) {
      console.log(`[TASK] Cancelled all pending: ${cancelled} tasks`);
    }
    return cancelled;
  }

  startHistoryCleanup(ttlMs: number, intervalMs: number): void {
    if (this.cleanupInterval) return;
    this.cleanupInterval = setInterval(() => {
      const cutoff = Date.now() - ttlMs;
      const terminalStates = [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED];
      const toRemove: TaskId[] = [];

      for (const [id, task] of this.tasks) {
        if (!terminalStates.includes(task.status)) continue;
        const completedTime = task.completed_at ? new Date(task.completed_at).getTime() : 0;
        if (completedTime > 0 && completedTime < cutoff) {
          toRemove.push(id);
        }
      }

      for (const id of toRemove) {
        this.tasks.delete(id);
      }

      if (toRemove.length > 0) {
        console.log(`[TASK] History cleanup: removed ${toRemove.length} expired tasks`);
      }
    }, intervalMs);
  }

  getStats() {
    this.pruneThroughputWindow();

    const completed = this.getTasksByStatus(TaskStatus.COMPLETED);
    const avgDuration =
      completed.length > 0
        ? Math.round(this.totalDurationMs / completed.length)
        : 0;

    return {
      tasks_queued: this.pendingQueue.length,
      tasks_assigned: this.getAssignedCount(),
      tasks_running: this.getRunningCount(),
      tasks_completed: this.completedCount,
      tasks_failed: this.failedCount,
      tasks_cancelled: this.cancelledCount,
      total_tasks: this.tasks.size,
      avg_task_duration_ms: avgDuration,
      throughput_per_sec: this.throughputWindow.length / 60,
    };
  }

  // ── Internal ─────────────────────────────────────────────────

  private insertByPriority(taskId: TaskId): void {
    const task = this.tasks.get(taskId);
    if (!task) return;

    // Insertion sort: higher priority first, then FIFO
    let inserted = false;
    for (let i = 0; i < this.pendingQueue.length; i++) {
      const existing = this.tasks.get(this.pendingQueue[i]);
      if (existing && task.priority > existing.priority) {
        this.pendingQueue.splice(i, 0, taskId);
        inserted = true;
        break;
      }
    }
    if (!inserted) {
      this.pendingQueue.push(taskId);
    }
  }

  private pruneThroughputWindow(): void {
    const cutoff = Date.now() - 60_000;
    this.throughputWindow = this.throughputWindow.filter((t) => t > cutoff);
  }
}
