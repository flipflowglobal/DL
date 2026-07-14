#!/bin/bash
# Reconcile revenue for revenue_system
cd "/home/userland/D.L/revenue_system"
python3 scripts/revenue_reconciliation.py data/revenue_system.db ${@}
