#!/bin/bash
# wave_new.sh — открыть волну в изолированном worktree (стандарт §23).
# Использование: GH_TOKEN=... scripts/wave_new.sh <trace> [имя]
set -euo pipefail
TRACE="${1:?использование: wave_new.sh <trace> [имя]}"
ROOT="${ROOT_DIR:-/home/z/my-project/work/khozyain}"
WAVES="${WAVES_DIR:-/home/z/my-project/work/waves}"
GT="${GH_TOKEN:?}"
CRED='!f() { echo "username=x-access-token"; echo "password='"$GT"'"; }; f'
cd "$ROOT"
git config core.fileMode false
git -c credential.helper="$CRED" fetch -q origin main
BR="wave/${TRACE}"
WT="${WAVES}/${TRACE}"
git worktree add -b "$BR" "$WT" origin/main
echo "ВОЛНА ОТКРЫТА: $WT"
echo "ветка: $BR от origin/main $(git rev-parse --short origin/main)"
