#!/data/data/com.termux/files/usr/bin/bash
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Same lookup order as revenue_system/revenue_recording.py (DB_FILENAMES)
DB=""
for cand in revenue.db aureon_revenue.db dl_revenue.db data/revenue.db; do
    [[ -f "$cand" ]] && { DB="$cand"; break; }
done
[[ -n "$DB" ]] || { echo "No revenue database found (revenue.db / data/revenue.db)"; exit 1; }
command -v sqlite3 >/dev/null || { echo "sqlite3 not installed (pkg install sqlite)"; exit 1; }
echo "Database: $DB"
echo "=== Revenue Summary (all time) ==="
sqlite3 "$DB" "SELECT chain, project, SUM(trade_count), ROUND(SUM(total_net),4) FROM revenue_summary GROUP BY chain, project;"
echo ""
echo "=== Today's Trades ==="
sqlite3 "$DB" "SELECT chain, COUNT(*), ROUND(SUM(gross_profit-fee_paid-gas_cost),4) net FROM flash_trades WHERE date(created_at)=date('now') AND status='success' GROUP BY chain;"
echo ""
echo "=== Latest Chain Health ==="
sqlite3 "$DB" "SELECT chain, status, latency_ms, block_number, checked_at FROM chain_health ORDER BY checked_at DESC LIMIT 12;"
