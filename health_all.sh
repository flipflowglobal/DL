#!/bin/bash
# Check health of ALL projects
echo "════════════════════════════════════════════════════════"
echo "CHECKING ALL PROJECTS"
echo "════════════════════════════════════════════════════════"
for dir in */; do
    [ -f "$dir/health.sh" ] && (cd "$dir" && bash health.sh 2>/dev/null | tail -5)
done
