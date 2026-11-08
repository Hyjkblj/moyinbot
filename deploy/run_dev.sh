#!/usr/bin/env bash
set -e

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project_dir="$(cd -- "$script_dir/.." && pwd)"
export PATH="$project_dir/.local/node/bin:$PATH"
export PYTHONNOUSERSITE=1
export PYTHONDONTWRITEBYTECODE=1

# Keep the same entry point on Windows while using the isolated D: Python environment.
case "$(uname -s)" in
  MINGW*|MSYS*)
    exec powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w "$script_dir/run_dev_windows.ps1")"
    ;;
esac

# PowerShell's default bash.exe may enter WSL for this Windows checkout.
# Reuse the installed Windows runtime rather than requiring a second Linux environment.
case "$(uname -r)" in
  *[Mm]icrosoft*)
    if [[ -f "$project_dir/.local/node/bin/node.exe" ]]; then
      windows_powershell="$(command -v powershell.exe || true)"
      if [[ -z "$windows_powershell" ]]; then
        windows_powershell="/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
      fi
      if [[ ! -x "$windows_powershell" ]]; then
        echo "Windows PowerShell interop is unavailable; run deploy/run_dev_windows.ps1 from PowerShell." >&2
        exit 1
      fi
      exec "$windows_powershell" -NoProfile -ExecutionPolicy Bypass -File "$(wslpath -w "$script_dir/run_dev_windows.ps1")"
    fi
    ;;
esac

stop_json_owner() {
  (
    cd "$project_dir/backend"
    ./.venv/bin/python -B -c 'from app.core.extension_state import shutdown_existing; shutdown_existing()'
  ) || true
}

cleanup() {
  trap - EXIT INT TERM
  kill "$backend_pid" "$frontend_pid" 2>/dev/null || true
  wait "$backend_pid" "$frontend_pid" 2>/dev/null || true
  stop_json_owner
}

stop_json_owner

(
  cd "$project_dir/backend"
  exec ./.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 9000
) &
backend_pid=$!

(
  cd "$project_dir/frontend"
  export VITE_API_PROXY_TARGET=http://127.0.0.1:9000
  exec npm run dev -- --port 6173 --strictPort
) &
frontend_pid=$!

trap cleanup EXIT INT TERM
wait -n "$backend_pid" "$frontend_pid"
