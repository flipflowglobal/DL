#!/bin/bash
# Reconcile revenue for hinsdale
cd "/home/userland/D.L/hinsdale"
python3 scripts/revenue_reconciliation.py data/hinsdale.db ${@}
