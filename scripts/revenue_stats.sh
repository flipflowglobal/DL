#!/data/data/com.termux/files/usr/bin/bash
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB="data/revenue.db"
[[ -f "$DB" ]] || { echo "No database at $DB"; exit 1; }
echo "=== Revenue Summary (all time) ==="
sqlite3 "$DB" "SELECT chain, project, SUM(trade_count), ROUND(SUM(total_net),4) FROM revenue_summary GROUP BY chain, project;"
echo ""
echo "=== Today's Trades ==="
sqlite3 "$DB" "SELECT chain, COUNT(*), ROUND(SUM(gross_profit-fee_paid-gas_cost),4) net FROM flash_trades WHERE date(created_at)=date('now') AND status='success' GROUP BY chain;"
echo ""
echo "=== Latest Chain Health ==="
sqlite3 "$DB" "SELECT chain, status, latency_ms, block_number, checked_at FROM chain_health ORDER BY checked_at DESC LIMIT 12;"
