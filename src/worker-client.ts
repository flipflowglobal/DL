// ============================================================
// JDL.X Cluster — Worker Client Library
// ============================================================
// Import on worker nodes to connect to the cluster master.
// Handles registration, heartbeat, task execution, and reporting.
// ============================================================

import WebSocket from "ws";
import type {
  WorkerId,
  WorkerRegistration,
  WorkerCapabilities,
  WsMessage,
} from "./types.ts";

export type TaskHandler = (
  taskType: string,
  params: Record<string, unknown>,
  chain?: string,
  onProgress?: (progress: number) => void
) => Promise<unknown>;

export interface WorkerClientOptions {
  masterUrl: string;
  workerId?: WorkerId;
  hostname?: string;
  version?: string;
  capabilities: WorkerCapabilities;
  heartbeatIntervalMs?: number;
  reconnectDelayMs?: number;
  maxReconnectAttempts?: number;
  taskHandler?: TaskHandler;
}

export class WorkerClient {
  private socket: WebSocket | null = null;
  private workerId: WorkerId;
  private hostname: string;
  private version: string;
  private capabilities: WorkerCapabilities;
  private masterUrl: string;
  private heartbeatIntervalMs: number;
  private reconnectDelayMs: number;
  private maxReconnectAttempts: number;
  private reconnectAttempts = 0;
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private taskHandler: TaskHandler | null;
  private startedAt: string;
  private runningTasks: Map<string, { cancel: () => void }> = new Map();
  private _disposed = false;
  private tasksCompleted = 0;
  private tasksFailed = 0;

  // Callbacks
  onConnected?: () => void;
  onDisconnected?: (code: number, reason: string) => void;
  onError?: (error: Error) => void;

  constructor(options: WorkerClientOptions) {
    this.masterUrl = options.masterUrl;
    this.workerId = options.workerId ?? `worker-${crypto.randomUUID().slice(0, 8)}`;
    this.hostname = options.hostname ?? (typeof process !== "undefined" ? (process.env.HOSTNAME || process.env.COMPUTERNAME || "unknown") : "browser");
    this.version = options.version ?? "1.0.0";
    this.capabilities = options.capabilities;
    this.heartbeatIntervalMs = options.heartbeatIntervalMs ?? 5_000;
    this.reconnectDelayMs = options.reconnectDelayMs ?? 3_000;
    this.maxReconnectAttempts = options.maxReconnectAttempts ?? 10;
    this.taskHandler = options.taskHandler ?? null;
    this.startedAt = new Date().toISOString();
  }

  // ── Connection ───────────────────────────────────────────────

  connect(): void {
    if (this._disposed) return;
    console.log(`[WORKER_CLIENT] Connecting to ${this.masterUrl}...`);

    try {
      this.socket = new WebSocket(this.masterUrl);
    } catch (err) {
      console.error(`[WORKER_CLIENT] Connection error:`, err);
      this.scheduleReconnect();
      return;
    }

    this.socket.onopen = () => {
      this.reconnectAttempts = 0;
      this.register();
      this.startHeartbeat();
      console.log(`[WORKER_CLIENT] Connected as ${this.workerId}`);
      this.onConnected?.();
    };

    this.socket.onclose = (event: WebSocket.CloseEvent) => {
      this.stopHeartbeat();
      this.socket = null;
      console.warn(
        `[WORKER_CLIENT] Disconnected: code=${event.code} reason=${event.reason}`
      );
      this.onDisconnected?.(event.code, event.reason);
      this.scheduleReconnect();
    };

    this.socket.onerror = (event: WebSocket.ErrorEvent) => {
      const error = event.error ?? new Error("WebSocket error");
      console.error(`[WORKER_CLIENT] Socket error:`, error);
      this.onError?.(error instanceof Error ? error : new Error(String(error)));
    };

    this.socket.onmessage = (event: WebSocket.MessageEvent) => {
      try {
        const message: WsMessage = JSON.parse(
          typeof event.data === "string" ? event.data : event.data.toString()
        );
        this.handleMessage(message);
      } catch (err) {
        console.error(`[WORKER_CLIENT] Failed to parse message:`, err);
      }
    };
  }

  disconnect(): void {
    this._disposed = true;
    this.stopHeartbeat();
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.socket) {
      try {
        this.socket.close(1000, "Client shutdown");
      } catch { /* ignore */ }
      this.socket = null;
    }
    // Cancel all running tasks
    for (const [taskId, task] of this.runningTasks) {
      task.cancel();
    }
    this.runningTasks.clear();
  }

  // ── Registration & Heartbeat ─────────────────────────────────

  private register(): void {
    const registration: WorkerRegistration = {
      worker_id: this.workerId,
      hostname: this.hostname,
      version: this.version,
      capabilities: this.capabilities,
      pid: typeof process !== "undefined" ? process.pid : 0,
      started_at: this.startedAt,
    };

    this.send({
      type: "worker:register",
      payload: registration,
      timestamp: new Date().toISOString(),
    });
  }

  private startHeartbeat(): void {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return;

      this.send({
        type: "worker:heartbeat",
        payload: {
          worker_id: this.workerId,
          timestamp: new Date().toISOString(),
          cpu_load: this.getCpuLoad(),
          memory_usage_mb: this.getMemoryUsage(),
          tasks_completed: this.tasksCompleted,
          tasks_failed: this.tasksFailed,
          current_load: this.runningTasks.size / (this.capabilities.max_concurrent_tasks || 1),
        },
        timestamp: new Date().toISOString(),
      });
    }, this.heartbeatIntervalMs);
  }

  private stopHeartbeat(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  // ── Message Handling ─────────────────────────────────────────

  private handleMessage(message: WsMessage): void {
    switch (message.type) {
      case "task:assign":
        this.handleTaskAssign(message.payload as Record<string, unknown>);
        break;

      case "task:cancel":
        this.handleTaskCancel(message.payload as Record<string, unknown>);
        break;

      case "ping":
        this.send({
          type: "pong",
          payload: { timestamp: new Date().toISOString() },
          timestamp: new Date().toISOString(),
        });
        break;

      default:
        console.log(`[WORKER_CLIENT] Unhandled message type: ${message.type}`);
    }
  }

  private async handleTaskAssign(payload: Record<string, unknown>): Promise<void> {
    const taskId = payload.task_id as string;
    const taskType = payload.type as string;
    const params = payload.params as Record<string, unknown>;
    const chain = payload.chain as string | undefined;
    const timeoutMs = (payload.timeout_ms as number) ?? 30_000;

    // Acknowledge
    this.send({
      type: "task:ack",
      payload: { task_id: taskId },
      timestamp: new Date().toISOString(),
    });

    // Mark running
    this.send({
      type: "task:running",
      payload: { task_id: taskId },
      timestamp: new Date().toISOString(),
    });

    if (!this.taskHandler) {
      this.send({
        type: "task:failed",
        payload: { task_id: taskId, error: "No task handler registered" },
        timestamp: new Date().toISOString(),
      });
      return;
    }

    const abortController = new AbortController();
    const timeoutId = setTimeout(() => abortController.abort(), timeoutMs);

    this.runningTasks.set(taskId, {
      cancel: () => abortController.abort(),
    });

    try {
      const onProgress = (progress: number): void => {
        this.send({
          type: "task:progress",
          payload: { task_id: taskId, progress },
          timestamp: new Date().toISOString(),
        });
      };

      const result = await this.taskHandler(taskType, params, chain, onProgress);

      clearTimeout(timeoutId);

      this.send({
        type: "task:completed",
        payload: { task_id: taskId, result },
        timestamp: new Date().toISOString(),
      });

      this.tasksCompleted++;
    } catch (err) {
      clearTimeout(timeoutId);

      const errorMessage =
        err instanceof Error
          ? err.name === "AbortError"
            ? "Task timed out"
            : err.message
          : String(err);

      this.send({
        type: "task:failed",
        payload: { task_id: taskId, error: errorMessage },
        timestamp: new Date().toISOString(),
      });

      this.tasksFailed++;
    } finally {
      this.runningTasks.delete(taskId);
    }
  }

  private handleTaskCancel(payload: Record<string, unknown>): void {
    const taskId = payload.task_id as string;
    const task = this.runningTasks.get(taskId);
    if (task) {
      task.cancel();
      this.runningTasks.delete(taskId);
      console.log(`[WORKER_CLIENT] Task cancelled: ${taskId}`);
    }
  }

  // ── Send ─────────────────────────────────────────────────────

  private send(message: WsMessage): void {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return;
    try {
      this.socket.send(JSON.stringify(message));
    } catch (err) {
      console.error(`[WORKER_CLIENT] Send failed:`, err);
    }
  }

  // ── Reconnect ────────────────────────────────────────────────

  private scheduleReconnect(): void {
    if (this._disposed) return;
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      console.error(
        `[WORKER_CLIENT] Max reconnect attempts (${this.maxReconnectAttempts}) reached. Giving up.`
      );
      return;
    }

    this.reconnectAttempts++;
    const delay = this.reconnectDelayMs * Math.min(this.reconnectAttempts, 5);

    console.log(
      `[WORKER_CLIENT] Reconnecting in ${delay}ms (attempt ${this.reconnectAttempts}/${this.maxReconnectAttempts})...`
    );

    this.reconnectTimer = setTimeout(() => {
      this.connect();
    }, delay);
  }

  // ── System Metrics (Node.js) ─────────────────────────────────

  private getCpuLoad(): number {
    if (typeof process === "undefined" || !process.cpuUsage) return 0;
    try {
      const usage = process.cpuUsage();
      return (usage.user + usage.system) / 1_000_000 / 100; // normalized 0-1 roughly
    } catch {
      return 0;
    }
  }

  private getMemoryUsage(): number {
    if (typeof process === "undefined" || !process.memoryUsage) return 0;
    try {
      return Math.round(process.memoryUsage().rss / 1024 / 1024);
    } catch {
      return 0;
    }
  }

  // ── Getters ──────────────────────────────────────────────────

  getId(): WorkerId {
    return this.workerId;
  }

  isConnected(): boolean {
    return this.socket?.readyState === WebSocket.OPEN;
  }
}
