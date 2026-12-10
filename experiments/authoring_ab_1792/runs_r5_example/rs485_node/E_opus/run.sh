#!/bin/bash
# usage: run.sh <script.py> [args...]  — always this worktree's kicad_mcp on PYTHONPATH
cd "$(dirname "$0")"
export PYTHONPATH=~/SilkRoute/kicad_mcp
exec ~/SilkRoute/kicad_mcp/.venv/bin/python "$@"
