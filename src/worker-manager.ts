// ============================================================
// JDL.X Cluster — Worker Pool Manager
// ============================================================

import type {
  WorkerId,
  WorkerRegistration,
  WorkerHeartbeat,
  WorkerState,
  TaskId,
  WsMessage,
} from "./types.ts";
import WebSocket from "ws";

const HEARTBEAT_TIMEOUT_MS = 15_000; // 15s without heartbeat = dead
const HEARTBEAT_CLEANUP_INTERVAL_MS = 10_000; // check every 10s

export class WorkerManager {
  private workers: Map<WorkerId, WorkerState> = new Map();
  private sockets: Map<WorkerId, WebSocket> = new Map();
  private cleanupTimer: ReturnType<typeof setInterval> | null = null;
  private onWorkerLost: ((workerId: WorkerId, tasks: TaskId[]) => void) | null = null;

  constructor() {
    this.startCleanupLoop();
  }

  // ── Lifecycle ────────────────────────────────────────────────

  setOnWorkerLost(callback: (workerId: WorkerId, tasks: TaskId[]) => void): void {
    this.onWorkerLost = callback;
  }

  private startCleanupLoop(): void {
    this.cleanupTimer = setInterval(() => {
      this.purgeStaleWorkers();
    }, HEARTBEAT_CLEANUP_INTERVAL_MS);
  }

  dispose(): void {
    if (this.cleanupTimer) {
      clearInterval(this.cleanupTimer);
      this.cleanupTimer = null;
    }
    // Close all worker sockets
    for (const [id, ws] of this.sockets) {
      try {
        ws.close(1001, "Cluster shutting down");
      } catch { /* ignore */ }
    }
    this.workers.clear();
    this.sockets.clear();
  }

  // ── Registration ─────────────────────────────────────────────

  registerWorker(
    socket: WebSocket,
    registration: WorkerRegistration
  ): WorkerState {
    const workerId = registration.worker_id;

    // If worker re-registers, close old socket
    const existingSocket = this.sockets.get(workerId);
    if (existingSocket && existingSocket.readyState === WebSocket.OPEN) {
      try {
        existingSocket.close(1000, "Replaced by new registration");
      } catch { /* ignore */ }
    }

    const state: WorkerState = {
      registration,
      last_heartbeat: new Date().toISOString(),
      connected: true,
      socket_ready: true,
      current_tasks: [],
      stats: {
        tasks_completed: 0,
        tasks_failed: 0,
        cpu_load: 0,
        memory_usage_mb: 0,
        current_load: 0,
      },
    };

    this.workers.set(workerId, state);
    this.sockets.set(workerId, socket);

    console.log(
      `[WORKER] Registered: ${workerId} @ ${registration.hostname} ` +
      `(capabilities: ${Object.entries(registration.capabilities)
        .filter(([, v]) => v === true || Array.isArray(v))
        .map(([k]) => k)
        .join(", ")})`
    );

    return state;
  }

  unregisterWorker(workerId: WorkerId): void {
    const worker = this.workers.get(workerId);
    if (!worker) return;

    console.log(`[WORKER] Unregistered: ${workerId}`);
    const tasks = [...worker.current_tasks];
    this.workers.delete(workerId);
    this.sockets.delete(workerId);

    if (tasks.length > 0 && this.onWorkerLost) {
      this.onWorkerLost(workerId, tasks);
    }
  }

  // ── Heartbeat ────────────────────────────────────────────────

  handleHeartbeat(heartbeat: WorkerHeartbeat): boolean {
    const worker = this.workers.get(heartbeat.worker_id);
    if (!worker) return false;

    worker.last_heartbeat = heartbeat.timestamp;
    worker.stats.tasks_completed = heartbeat.tasks_completed;
    worker.stats.tasks_failed = heartbeat.tasks_failed;
    worker.stats.cpu_load = heartbeat.cpu_load;
    worker.stats.memory_usage_mb = heartbeat.memory_usage_mb;
    worker.stats.current_load = heartbeat.current_load;
    worker.connected = true;

    return true;
  }

  // ── Query ────────────────────────────────────────────────────

  getWorker(workerId: WorkerId): WorkerState | undefined {
    return this.workers.get(workerId);
  }

  getAllWorkers(): WorkerState[] {
    return Array.from(this.workers.values());
  }

  getConnectedWorkers(): WorkerState[] {
    return this.getAllWorkers().filter((w) => w.connected);
  }

  getActiveWorkerCount(): number {
    return this.getConnectedWorkers().length;
  }

  getWorkerCount(): number {
    return this.workers.size;
  }

  /** Find the best worker for a task based on load and capabilities */
  selectWorkerForTask(
    requiredCapability: "mempool_scanning" | "path_finding" | "risk_assessment",
    chain?: string
  ): { workerId: WorkerId; state: WorkerState } | null {
    const candidates = this.getConnectedWorkers().filter((w) => {
      const caps = w.registration.capabilities;

      // Check required capability
      if (!caps[requiredCapability]) return false;

      // Check chain support if specified
      if (chain && caps.chain_support.length > 0) {
        if (!caps.chain_support.includes(chain)) return false;
      }

      // Check if worker has capacity
      if (w.current_tasks.length >= caps.max_concurrent_tasks) return false;

      // Check load threshold
      if (w.stats.current_load >= 0.9) return false;

      return true;
    });

    if (candidates.length === 0) return null;

    // Select worker with lowest current load
    candidates.sort((a, b) => a.stats.current_load - b.stats.current_load);

    const best = candidates[0];
    const workerId = best.registration.worker_id;

    return { workerId, state: best };
  }

  // ── Task tracking ────────────────────────────────────────────

  assignTaskToWorker(workerId: WorkerId, taskId: TaskId): boolean {
    const worker = this.workers.get(workerId);
    if (!worker) return false;
    if (!worker.current_tasks.includes(taskId)) {
      worker.current_tasks.push(taskId);
    }
    return true;
  }

  removeTaskFromWorker(workerId: WorkerId, taskId: TaskId): boolean {
    const worker = this.workers.get(workerId);
    if (!worker) return false;
    const idx = worker.current_tasks.indexOf(taskId);
    if (idx !== -1) {
      worker.current_tasks.splice(idx, 1);
      return true;
    }
    return false;
  }

  getWorkerTasks(workerId: WorkerId): TaskId[] {
    return this.workers.get(workerId)?.current_tasks ?? [];
  }

  // ── Socket lifecycle ─────────────────────────────────────────

  /** Mark a worker as disconnected when its WebSocket closes.
   *  Returns the worker ID if found, or null if no worker owned the socket. */
  handleSocketClose(ws: WebSocket): WorkerId | null {
    for (const [id, socket] of this.sockets) {
      if (socket === ws) {
        const worker = this.workers.get(id);
        if (worker) {
          worker.connected = false;
          console.log(`[WORKER] Socket closed — marked disconnected: ${id}`);
          return id;
        }
      }
    }
    return null;
  }

  // ── Messaging ────────────────────────────────────────────────

  sendToWorker(workerId: WorkerId, message: WsMessage): boolean {
    const socket = this.sockets.get(workerId);
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    try {
      socket.send(JSON.stringify(message));
      return true;
    } catch (err) {
      console.error(`[WORKER] Send failed to ${workerId}:`, err);
      this.unregisterWorker(workerId);
      return false;
    }
  }

  broadcastToWorkers(message: WsMessage, excludeId?: WorkerId): number {
    let sent = 0;
    for (const [id, socket] of this.sockets) {
      if (id === excludeId) continue;
      if (socket.readyState === WebSocket.OPEN) {
        try {
          socket.send(JSON.stringify(message));
          sent++;
        } catch { /* skip failed */ }
      }
    }
    return sent;
  }

  // ── Maintenance ──────────────────────────────────────────────

  private purgeStaleWorkers(): void {
    const now = Date.now();
    const staleIds: WorkerId[] = [];

    for (const [id, worker] of this.workers) {
      const lastHb = new Date(worker.last_heartbeat).getTime();
      if (now - lastHb > HEARTBEAT_TIMEOUT_MS) {
        staleIds.push(id);
      }
    }

    for (const id of staleIds) {
      console.warn(`[WORKER] Stale worker removed (no heartbeat): ${id}`);
      this.unregisterWorker(id);
    }
  }

  getAverageLoad(): number {
    const workers = this.getConnectedWorkers();
    if (workers.length === 0) return 0;
    const total = workers.reduce((sum, w) => sum + w.stats.current_load, 0);
    return total / workers.length;
  }
}
