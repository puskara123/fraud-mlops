#!/usr/bin/env bash
# Prints the path of a virtualenv matching the current requirements files; builds it once.
# Jenkins reuses it across builds, so only a requirements change triggers a fresh install.
# Usage: VENV=$(scripts/ci_venv.sh)        (VENV_ROOT overrides /var/lib/jenkins/venvs)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
root="${VENV_ROOT:-/var/lib/jenkins/venvs}"
hash=$(cat requirements*.txt 2>/dev/null | sha256sum | cut -c1-12)
venv="$root/fraud-$hash"
if [ ! -x "$venv/bin/python" ]; then
  mkdir -p "$root"
  python3 -m venv "$venv" >&2
  "$venv/bin/pip" install -q --upgrade pip >&2
  for f in requirements.txt requirements-ml.txt requirements-dev.txt; do
    if [ -f "$f" ]; then "$venv/bin/pip" install -q -r "$f" >&2; fi
  done
fi
echo "$venv"
