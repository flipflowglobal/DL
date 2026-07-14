#!/bin/bash
# Reconcile revenue for vault
cd "/home/userland/D.L/vault"
python3 scripts/revenue_reconciliation.py data/vault.db ${@}
