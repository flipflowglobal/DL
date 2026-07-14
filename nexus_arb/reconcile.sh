#!/bin/bash
# Reconcile revenue for nexus_arb
cd "/home/userland/D.L/nexus_arb"
python3 scripts/revenue_reconciliation.py data/nexus_arb.db ${@}
