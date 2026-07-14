#!/bin/bash
# Reconcile revenue for tests
cd "/home/userland/D.L/tests"
python3 scripts/revenue_reconciliation.py data/tests.db ${@}
