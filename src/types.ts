// ============================================================
// JDL.X Cluster — Type Definitions
// ============================================================

/** Unique worker identifier */
export type WorkerId = string;

/** Unique task identifier */
export type TaskId = string;

/** Cluster node capability flags */
export interface WorkerCapabilities {
  mempool_scanning: boolean;
  path_finding: boolean;
  risk_assessment: boolean;
  chain_support: string[];
  max_concurrent_tasks: number;
}

/** Worker registration payload (sent on connect) */
export interface WorkerRegistration {
  worker_id: WorkerId;
  hostname: string;
  version: string;
  capabilities: WorkerCapabilities;
  pid: number;
  started_at: string;
}

/** Heartbeat payload from worker */
export interface WorkerHeartbeat {
  worker_id: WorkerId;
  timestamp: string;
  cpu_load: number;
  memory_usage_mb: number;
  tasks_completed: number;
  tasks_failed: number;
  current_load: number; // 0.0 - 1.0
}

/** Worker status (server-side view) */
export interface WorkerState {
  registration: WorkerRegistration;
  last_heartbeat: string;
  connected: boolean;
  socket_ready: boolean;
  current_tasks: TaskId[];
  stats: {
    tasks_completed: number;
    tasks_failed: number;
    cpu_load: number;
    memory_usage_mb: number;
    current_load: number;
  };
}

/** Task priority levels */
export enum TaskPriority {
  LOW = 0,
  NORMAL = 1,
  HIGH = 2,
  CRITICAL = 3,
}

/** Task status enum */
export enum TaskStatus {
  PENDING = "pending",
  ASSIGNED = "assigned",
  RUNNING = "running",
  COMPLETED = "completed",
  FAILED = "failed",
  CANCELLED = "cancelled",
  TIMEOUT = "timeout",
}

/** Task input payload */
export interface TaskInput {
  type: TaskType;
  params: Record<string, unknown>;
  priority?: TaskPriority;
  timeout_ms?: number;
  chain?: string;
}

/** Task type discriminator */
export enum TaskType {
  MEMPOOL_SCAN = "mempool_scan",
  PATH_FINDING = "path_finding",
  RISK_ASSESSMENT = "risk_assessment",
  CUSTOM = "custom",
}

/** A task in the queue */
export interface Task {
  id: TaskId;
  type: TaskType;
  status: TaskStatus;
  priority: TaskPriority;
  params: Record<string, unknown>;
  chain?: string;
  created_at: string;
  assigned_at?: string;
  started_at?: string;
  completed_at?: string;
  assigned_to?: WorkerId;
  result?: unknown;
  error?: string;
  timeout_ms: number;
  progress?: number; // 0-100
}

/** Mempool scan payload */
export interface MempoolScanParams {
  chain: string;
  max_txns?: number;
  filter_types?: string[]; // e.g. ["swap", "flash_loan", "arbitrage"]
  since_block?: number;
}

/** Path finding payload */
export interface PathFindingParams {
  chain: string;
  token_in: string;
  token_out: string;
  amount_in: string;
  max_hops?: number;
  dexes?: string[];
  min_liquidity_usd?: number;
}

/** Risk assessment payload */
export interface RiskAssessmentParams {
  chain: string;
  targets: string[]; // token addresses or pool addresses
  metrics?: string[]; // e.g. ["impermanent_loss", "slippage", "liquidity", "volatility"]
}

/** WebSocket message envelope */
export interface WsMessage {
  type: string;
  payload: unknown;
  timestamp: string;
  sender?: WorkerId;
}

/** Cluster stats */
export interface ClusterStats {
  uptime_seconds: number;
  total_workers: number;
  active_workers: number;
  tasks_queued: number;
  tasks_running: number;
  tasks_completed: number;
  tasks_failed: number;
  tasks_cancelled: number;
  avg_task_duration_ms: number;
  throughput_per_sec: number;
  worker_load_avg: number;
  memory_usage: NodeJS.MemoryUsage;
  timestamp: string;
}

/** Health check response */
export interface ClusterHealth {
  status: "healthy" | "degraded" | "unhealthy";
  uptime: number;
  version: string;
  cluster_name: string;
  active_workers: number;
  total_workers: number;
  tasks_pending: number;
  tasks_running: number;
  avg_latency_ms: number;
  timestamp: string;
}

/** Cancel task response */
export interface CancelResult {
  task_id: TaskId;
  cancelled: boolean;
  previous_status: TaskStatus;
}
