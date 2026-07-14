#!/bin/bash
# Reconcile revenue for kernel
cd "/home/userland/D.L/kernel"
python3 scripts/revenue_reconciliation.py data/kernel.db ${@}
