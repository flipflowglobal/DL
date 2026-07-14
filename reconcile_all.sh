#!/bin/bash
# Reconcile revenue for ALL projects
echo "════════════════════════════════════════════════════════"
echo "RECONCILING ALL PROJECTS"
echo "════════════════════════════════════════════════════════"
for dir in */; do
    if [ -f "$dir/reconcile.sh" ]; then
        echo -e "\nProject: $dir"
        (cd "$dir" && bash reconcile.sh 2>/dev/null | grep -E "^(✓|⚠|❌|On-chain|DB)")
    fi
done
