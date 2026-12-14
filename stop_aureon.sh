#!/bin/bash

echo "Stopping AUREON..."

pkill -f "uvicorn main:app" || true

echo "AUREON stopped"
