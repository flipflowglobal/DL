#!/bin/bash
# Reconcile revenue for agents
cd "/home/userland/D.L/agents"
python3 scripts/revenue_reconciliation.py data/agents.db ${@}
