#!/bin/bash
# Health check for agents
cd "/home/userland/D.L/agents"
python3 scripts/chain_monitor.py data/agents.db ${@}
