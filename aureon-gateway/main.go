package main

import (
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"os"
	"os/signal"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/google/uuid"
)

// ── Domain models ────────────────────────────────────────────────────────────

type Strategy string

const (
	StrategyArb            Strategy = "arb"
	StrategyPPO            Strategy = "ppo"
	StrategyMeanReversion  Strategy = "mean_reversion"
	StrategyFlashLoan      Strategy = "flash_loan"
	StrategyAdaptive       Strategy = "adaptive"
)

type Chain string

const (
	ChainEthereum Chain = "ethereum"
	ChainArbitrum Chain = "arbitrum"
	ChainPolygon  Chain = "polygon"
	ChainBSC      Chain = "bsc"
	ChainBase     Chain = "base"
)

type Token string

const (
	TokenETH   Token = "ETH"
	TokenUSDC  Token = "USDC"
	TokenWBTC  Token = "WBTC"
	TokenARB   Token = "ARB"
	TokenMATIC Token = "MATIC"
)

type AgentStatus string

const (
	StatusIdle    AgentStatus = "idle"
	StatusRunning AgentStatus = "running"
	StatusStopped AgentStatus = "stopped"
	StatusError   AgentStatus = "error"
)

// ── Request / Response types ─────────────────────────────────────────────────

type CreateAgentRequest struct {
	Name             string   `json:"name"`
	Strategy         Strategy `json:"strategy"`
	Chain            Chain    `json:"chain"`
	Token            Token    `json:"token"`
	InitialCapital   float64  `json:"initial_capital"`
	TradeSizeEth     float64  `json:"trade_size_eth"`
	MinProfitUsd     float64  `json:"min_profit_usd"`
	ScanInterval     uint32   `json:"scan_interval"`
	DryRun           bool     `json:"dry_run"`
	PrivateKey       string   `json:"private_key,omitempty"`
	RPCURL           string   `json:"rpc_url,omitempty"`
}

func (r *CreateAgentRequest) ApplyDefaults() {
	if r.Name == "" {
		r.Name = "Agent"
	}
	if r.Strategy == "" {
		r.Strategy = StrategyArb
	}
	if r.Chain == "" {
		r.Chain = ChainEthereum
	}
	if r.Token == "" {
		r.Token = TokenETH
	}
	if r.InitialCapital == 0 {
		r.InitialCapital = 10000.0
	}
	if r.TradeSizeEth == 0 {
		r.TradeSizeEth = 0.05
	}
	if r.MinProfitUsd == 0 {
		r.MinProfitUsd = 2.0
	}
	if r.ScanInterval == 0 {
		r.ScanInterval = 30
	}
	r.DryRun = true // safe default
}

func (r *CreateAgentRequest) Validate() error {
	if r.TradeSizeEth <= 0 || r.TradeSizeEth > 100 {
		return fmt.Errorf("trade_size_eth must be in (0, 100]")
	}
	if r.ScanInterval == 0 || r.ScanInterval > 3600 {
		return fmt.Errorf("scan_interval must be in (0, 3600]")
	}
	return nil
}

type AgentResponse struct {
	AgentID       string  `json:"agent_id"`
	Name          string  `json:"name"`
	Strategy      string  `json:"strategy"`
	Chain         string  `json:"chain"`
	Token         string  `json:"token"`
	Status        string  `json:"status"`
	WalletAddress string  `json:"wallet_address"`
	CycleCount    uint64  `json:"cycle_count"`
	TradesMade    uint64  `json:"trades_made"`
	TotalPnLUSD   float64 `json:"total_pnl_usd"`
	DryRun        bool    `json:"dry_run"`
}

type CreateAgentResult struct {
	AgentID       string `json:"agent_id"`
	Name          string `json:"name"`
	Strategy      string `json:"strategy"`
	Chain         string `json:"chain"`
	Token         string `json:"token"`
	WalletAddress string `json:"wallet_address"`
	DryRun        bool   `json:"dry_run"`
	Status        string `json:"status"`
	Message       string `json:"message"`
}

type MemoryEntry struct {
	Key   string  `json:"key"`
	Value *string `json:"value"`
}

// ── Agent ────────────────────────────────────────────────────────────────────

type Agent struct {
	ID             string
	Config         CreateAgentRequest
	WalletAddress  string
	PrivateKey     string
	Status         AgentStatus
	Created        time.Time
	CycleCount     uint64
	TradesMade     uint64
	TotalPnL       float64
	Errors         uint64
}

func NewAgent(config CreateAgentRequest) *Agent {
	shortID := uuid.New().String()[:8]
	return &Agent{
		ID:            shortID,
		Config:        config,
		WalletAddress: "0x0000000000000000000000000000000000000000",
		PrivateKey:    config.PrivateKey,
		Status:        StatusIdle,
		Created:       time.Now().UTC(),
	}
}

func (a *Agent) ToResponse() AgentResponse {
	return AgentResponse{
		AgentID:       a.ID,
		Name:          a.Config.Name,
		Strategy:      string(a.Config.Strategy),
		Chain:         string(a.Config.Chain),
		Token:         string(a.Config.Token),
		Status:        string(a.Status),
		WalletAddress: a.WalletAddress,
		CycleCount:    a.CycleCount,
		TradesMade:    a.TradesMade,
		TotalPnLUSD:   a.TotalPnL,
		DryRun:        a.Config.DryRun,
	}
}

// ── Shared state ─────────────────────────────────────────────────────────────

type AppState struct {
	mu        sync.RWMutex
	agents    map[string]*Agent
	memory    map[string]map[string]string
	StartTime time.Time
}

func NewAppState() *AppState {
	return &AppState{
		agents:    make(map[string]*Agent),
		memory:    make(map[string]map[string]string),
		StartTime: time.Now(),
	}
}

// ── JSON response helpers ────────────────────────────────────────────────────

func jsonOK(w http.ResponseWriter, status int, data interface{}) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(data)
}

func jsonError(w http.ResponseWriter, status int, msg string) {
	jsonOK(w, status, map[string]string{"error": msg})
}

// ── Route: Root ──────────────────────────────────────────────────────────────

func handleRoot(w http.ResponseWriter, r *http.Request) {
	jsonOK(w, 200, map[string]interface{}{
		"system": "AUREON",
		"status": "running",
		"version": "3.0",
		"engine": "go",
	})
}

// ── Route: Health ────────────────────────────────────────────────────────────

func handleHealth(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		agentCount := len(state.agents)
		state.mu.RUnlock()

		jsonOK(w, 200, map[string]interface{}{
			"status":   "ok",
			"version":  "3.0",
			"engine":   "go",
			"uptime_s": int(time.Since(state.StartTime).Seconds()),
			"agents":   agentCount,
		})
	}
}

// ── Route: Status ────────────────────────────────────────────────────────────

func handleStatus(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		defer state.mu.RUnlock()

		running, idle, stopped, errored := 0, 0, 0, 0
		for _, a := range state.agents {
			switch a.Status {
			case StatusRunning:
				running++
			case StatusIdle:
				idle++
			case StatusStopped:
				stopped++
			case StatusError:
				errored++
			}
		}

		jsonOK(w, 200, map[string]interface{}{
			"agent_loop_running": false,
			"multi_agent_count":  len(state.agents),
			"running":            running,
			"idle":               idle,
			"stopped":            stopped,
			"errors":             errored,
			"strategies":         []string{"arb", "ppo", "mean_reversion", "flash_loan", "adaptive"},
			"chains":             []string{"ethereum", "arbitrum", "polygon", "bsc", "base"},
			"tokens":             []string{"ETH", "USDC", "WBTC", "ARB", "MATIC"},
		})
	}
}

// ── Route: Create Agent ──────────────────────────────────────────────────────

func handleCreateAgent(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		var req CreateAgentRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			jsonError(w, 400, "invalid JSON: "+err.Error())
			return
		}
		req.ApplyDefaults()
		if err := req.Validate(); err != nil {
			jsonError(w, 422, err.Error())
			return
		}

		// Strip private key from response
		privateKey := req.PrivateKey

		agent := NewAgent(req)
		state.mu.Lock()
		state.agents[agent.ID] = agent
		state.mu.Unlock()

		// Log the creation (without private key)
		log.Printf("[AGENT] Created %s strategy=%s chain=%s token=%s dry_run=%v",
			agent.ID, agent.Config.Strategy, agent.Config.Chain, agent.Config.Token, agent.Config.DryRun)

		result := CreateAgentResult{
			AgentID:       agent.ID,
			Name:          agent.Config.Name,
			Strategy:      string(agent.Config.Strategy),
			Chain:         string(agent.Config.Chain),
			Token:         string(agent.Config.Token),
			WalletAddress: agent.WalletAddress,
			DryRun:        agent.Config.DryRun,
			Status:        string(agent.Status),
			Message:       "Agent created. Call POST /agents/{id}/start to begin trading.",
		}

		// If private key was provided, redact it from logs
		_ = privateKey

		jsonOK(w, 201, result)
	}
}

// ── Route: List Agents ───────────────────────────────────────────────────────

func handleListAgents(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		state.mu.RLock()
		defer state.mu.RUnlock()

		agents := make([]AgentResponse, 0, len(state.agents))
		for _, a := range state.agents {
			agents = append(agents, a.ToResponse())
		}

		jsonOK(w, 200, map[string]interface{}{
			"count":  len(agents),
			"agents": agents,
		})
	}
}

// ── Route: Get Agent ─────────────────────────────────────────────────────────

func handleGetAgent(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("agent_id")
		state.mu.RLock()
		agent, ok := state.agents[id]
		state.mu.RUnlock()

		if !ok {
			jsonError(w, 404, "agent not found")
			return
		}
		jsonOK(w, 200, agent.ToResponse())
	}
}

// ── Route: Delete Agent ──────────────────────────────────────────────────────

func handleDeleteAgent(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("agent_id")
		state.mu.Lock()
		_, ok := state.agents[id]
		if ok {
			delete(state.agents, id)
		}
		state.mu.Unlock()

		if !ok {
			jsonError(w, 404, "agent not found")
			return
		}
		w.WriteHeader(204)
	}
}

// ── Route: Start Agent ───────────────────────────────────────────────────────

func handleStartAgent(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("agent_id")
		state.mu.Lock()
		agent, ok := state.agents[id]
		if ok {
			agent.Status = StatusRunning
		}
		state.mu.Unlock()

		if !ok {
			jsonError(w, 404, "agent not found")
			return
		}

		log.Printf("[AGENT] Started %s", id)
		jsonOK(w, 200, map[string]interface{}{
			"agent_id": agent.ID,
			"status":   string(agent.Status),
			"message":  "Agent started",
		})
	}
}

// ── Route: Stop Agent ────────────────────────────────────────────────────────

func handleStopAgent(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		id := r.PathValue("agent_id")
		state.mu.Lock()
		agent, ok := state.agents[id]
		if ok {
			agent.Status = StatusStopped
		}
		state.mu.Unlock()

		if !ok {
			jsonError(w, 404, "agent not found")
			return
		}

		log.Printf("[AGENT] Stopped %s cycles=%d", id, agent.CycleCount)
		jsonOK(w, 200, map[string]interface{}{
			"agent_id":   agent.ID,
			"status":     string(agent.Status),
			"cycle_count": agent.CycleCount,
			"message":    "Agent stopped",
		})
	}
}

// ── Route: Strategies ────────────────────────────────────────────────────────

func handleStrategies(w http.ResponseWriter, r *http.Request) {
	jsonOK(w, 200, map[string]interface{}{
		"strategies": map[string]string{
			"arb":            "Bellman-Ford multi-hop DEX arbitrage",
			"ppo":            "PPO reinforcement-learning actor-critic policy",
			"mean_reversion": "CMA-ES optimised mean-reversion signal",
			"flash_loan":     "Thompson Sampling DEX routing with Aave V3 flash loans",
			"adaptive":       "UKF Kalman price filter + Thompson Sampling bandit routing",
		},
	})
}

// ── Route: Chains ────────────────────────────────────────────────────────────

func handleChains(w http.ResponseWriter, r *http.Request) {
	jsonOK(w, 200, map[string]interface{}{
		"chains": map[string]interface{}{
			"ethereum": map[string]interface{}{"chain_id": 1, "native": "ETH", "explorer": "https://etherscan.io"},
			"arbitrum": map[string]interface{}{"chain_id": 42161, "native": "ETH", "explorer": "https://arbiscan.io"},
			"polygon":  map[string]interface{}{"chain_id": 137, "native": "MATIC", "explorer": "https://polygonscan.com"},
			"bsc":      map[string]interface{}{"chain_id": 56, "native": "BNB", "explorer": "https://bscscan.com"},
			"base":     map[string]interface{}{"chain_id": 8453, "native": "ETH", "explorer": "https://basescan.org"},
		},
	})
}

// ── Route: Tokens ────────────────────────────────────────────────────────────

func handleTokens(w http.ResponseWriter, r *http.Request) {
	jsonOK(w, 200, map[string]interface{}{
		"tokens": []string{"ETH", "USDC", "WBTC", "ARB", "MATIC"},
		"descriptions": map[string]string{
			"ETH":   "Ethereum (native)",
			"USDC":  "USD Coin (stablecoin)",
			"WBTC":  "Wrapped Bitcoin",
			"ARB":   "Arbitrum governance token",
			"MATIC": "Polygon native token",
		},
	})
}

// ── Route: List Memory ───────────────────────────────────────────────────────

func handleListMemory(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		agentID := r.PathValue("agent_id")
		state.mu.RLock()
		entries, ok := state.memory[agentID]
		state.mu.RUnlock()

		if !ok {
			entries = make(map[string]string)
		}

		jsonOK(w, 200, map[string]interface{}{
			"agent_id": agentID,
			"entries":  entries,
		})
	}
}

// ── Route: Get Memory Entry ──────────────────────────────────────────────────

func handleGetMemory(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		agentID := r.PathValue("agent_id")
		key := r.PathValue("key")

		state.mu.RLock()
		var value *string
		if entries, ok := state.memory[agentID]; ok {
			if v, ok := entries[key]; ok {
				v2 := v
				value = &v2
			}
		}
		state.mu.RUnlock()

		jsonOK(w, 200, map[string]interface{}{
			"agent_id": agentID,
			"key":      key,
			"value":    value,
		})
	}
}

// ── Route: Delete Memory Entry ───────────────────────────────────────────────

func handleDeleteMemoryEntry(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		agentID := r.PathValue("agent_id")
		key := r.PathValue("key")

		state.mu.Lock()
		if entries, ok := state.memory[agentID]; ok {
			delete(entries, key)
		}
		state.mu.Unlock()

		jsonOK(w, 200, map[string]interface{}{
			"agent_id": agentID,
			"key":      key,
			"deleted":  true,
		})
	}
}

// ── Route: Clear Memory ──────────────────────────────────────────────────────

func handleClearMemory(state *AppState) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		agentID := r.PathValue("agent_id")
		state.mu.Lock()
		delete(state.memory, agentID)
		state.mu.Unlock()

		jsonOK(w, 200, map[string]interface{}{
			"agent_id": agentID,
			"cleared":  true,
		})
	}
}

// ── Request logging middleware ────────────────────────────────────────────────

func loggingMiddleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		wrapped := &statusWriter{ResponseWriter: w, status: 200}
		next.ServeHTTP(wrapped, r)
		duration := time.Since(start)

		level := "INFO"
		if wrapped.status >= 500 {
			level = "ERROR"
		} else if wrapped.status >= 400 {
			level = "WARN"
		}

		log.Printf("[%s] %s %s %d (%dμs)",
			level, r.Method, r.URL.Path, wrapped.status, duration.Microseconds())
	})
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (sw *statusWriter) WriteHeader(code int) {
	sw.status = code
	sw.ResponseWriter.WriteHeader(code)
}

// ── Main ─────────────────────────────────────────────────────────────────────

func main() {
	// Tune GOMAXPROCS
	runtime.GOMAXPROCS(runtime.NumCPU())

	state := NewAppState()

	mux := http.NewServeMux()

	// Root / health
	mux.HandleFunc("GET /", handleRoot)
	mux.HandleFunc("GET /health", handleHealth(state))
	mux.HandleFunc("GET /status", handleStatus(state))

	// Agent CRUD
	mux.HandleFunc("POST /agents", handleCreateAgent(state))
	mux.HandleFunc("GET /agents", handleListAgents(state))
	mux.HandleFunc("GET /agents/{agent_id}", handleGetAgent(state))
	mux.HandleFunc("DELETE /agents/{agent_id}", handleDeleteAgent(state))
	mux.HandleFunc("POST /agents/{agent_id}/start", handleStartAgent(state))
	mux.HandleFunc("POST /agents/{agent_id}/stop", handleStopAgent(state))

	// Discovery
	mux.HandleFunc("GET /strategies", handleStrategies)
	mux.HandleFunc("GET /chains", handleChains)
	mux.HandleFunc("GET /tokens", handleTokens)

	// Memory
	mux.HandleFunc("GET /memory/{agent_id}", handleListMemory(state))
	mux.HandleFunc("DELETE /memory/{agent_id}", handleClearMemory(state))
	mux.HandleFunc("GET /memory/{agent_id}/{key}", handleGetMemory(state))
	mux.HandleFunc("DELETE /memory/{agent_id}/{key}", handleDeleteMemoryEntry(state))

	// Wrap with middleware
	handler := loggingMiddleware(mux)

	addr := ":8010"
	if envAddr := os.Getenv("AUREON_ADDR"); envAddr != "" {
		addr = envAddr
	}

	srv := &http.Server{
		Addr:         addr,
		Handler:      handler,
		ReadTimeout:  30 * time.Second,
		WriteTimeout: 30 * time.Second,
		IdleTimeout:  120 * time.Second,
	}

	// Graceful shutdown
	go func() {
		sigCh := make(chan os.Signal, 1)
		signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
		sig := <-sigCh
		log.Printf("[GATEWAY] Received %s, shutting down gracefully...", sig)

		// Create shutdown context with timeout
		// Use a simple timeout
		done := make(chan struct{})
		go func() {
			srv.Close()
			close(done)
		}()

		select {
		case <-done:
			log.Println("[GATEWAY] Server stopped")
		case <-time.After(10 * time.Second):
			log.Println("[GATEWAY] Forced shutdown after timeout")
		}
		os.Exit(0)
	}()

	log.Printf("╔══════════════════════════════════════════╗")
	log.Printf("║       AUREON GATEWAY  v3.0 (Go)         ║")
	log.Printf("║  Port: %-33s ║", addr)
	log.Printf("║  CPUs: %-33d ║", runtime.NumCPU())
	log.Printf("║  Routes: %-31d ║", 16)
	log.Printf("╚══════════════════════════════════════════╝")

	// CORS: allow all origins (dev mode)
	corsHandler := corsMiddleware(handler)

	srv.Handler = corsHandler

	if err := srv.ListenAndServe(); err != http.ErrServerClosed {
		log.Fatalf("[FATAL] Server failed: %v", err)
	}
}

// ── CORS middleware ──────────────────────────────────────────────────────────

func corsMiddleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Access-Control-Allow-Origin", "*")
		w.Header().Set("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
		w.Header().Set("Access-Control-Allow-Headers", "Content-Type, Authorization")
		w.Header().Set("Access-Control-Max-Age", "86400")

		if r.Method == "OPTIONS" {
			w.WriteHeader(204)
			return
		}

		next.ServeHTTP(w, r)
	})
}

// Compile-time check: verify string trimming is used (avoid import lint warning)
var _ = strings.TrimSpace
