#!/bin/bash
# Double-click to open the floating Prose Voice controller.
cd "$(dirname "$0")" || exit 1
exec python3 src/controller.py
