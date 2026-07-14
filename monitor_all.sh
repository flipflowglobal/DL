#!/bin/bash
# Start monitoring daemon for ALL projects
echo "════════════════════════════════════════════════════════"
echo "STARTING MONITORS FOR ALL PROJECTS"
echo "════════════════════════════════════════════════════════"
for dir in */; do
    if [ -f "$dir/monitor.sh" ]; then
        echo "Starting: $dir"
        (cd "$dir" && bash monitor.sh)
    fi
done
echo "All monitors started"
