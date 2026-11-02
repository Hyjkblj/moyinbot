#!/usr/bin/env bash
# Create a consistent rehearsal bundle from the existing Docker deployment.
# Run as a child script on the old server; do not source it into a login shell.
set -Eeuo pipefail
umask 077

source_root="${MOYIN_SOURCE_ROOT:-/opt/moyin/app}"
backup_root="${MOYIN_BACKUP_ROOT:-/opt/moyin/backups}"
resume_required=0

dc() {
  docker compose \
    --env-file "$source_root/deploy/.env.integration" \
    -f "$source_root/deploy/docker-compose.integration.yml" \
    -f "$source_root/deploy/docker-compose.nginx.yml" \
    "$@"
}

restore_on_exit() {
  local result=$?
  trap - EXIT
  if (( resume_required )); then
    echo "Restoring the old backend and AstrBot after an interrupted snapshot." >&2
    if ! dc start backend astrbot >/dev/null; then
      echo "Service restoration failed. Run the Compose start command manually." >&2
      result=1
    fi
  fi
  exit "$result"
}

trap restore_on_exit EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

for tool in docker tar gzip sha256sum du df awk realpath; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "Required command is unavailable: $tool" >&2
    exit 1
  fi
done

for required_path in \
  backend/.env \
  backend/storage \
  backend/scripts \
  deploy/.env.integration \
  deploy/docker-compose.integration.yml \
  deploy/docker-compose.nginx.yml \
  deploy/astrbot-data \
  integrations/astrbot_plugin_moyin; do
  if [[ ! -e "$source_root/$required_path" ]]; then
    echo "Required source path is missing: $source_root/$required_path" >&2
    exit 1
  fi
done

backend_id="$(dc ps -q backend)"
frontend_id="$(dc ps -q frontend)"
astrbot_id="$(dc ps -q astrbot)"
for container_id in "$backend_id" "$frontend_id" "$astrbot_id"; do
  if [[ -z "$container_id" || "$container_id" == *$'\n'* ]]; then
    echo "Expected exactly one running container per service." >&2
    exit 1
  fi
  if [[ "$(docker inspect --format '{{.State.Running}}' "$container_id")" != true ]]; then
    echo "All three source containers must be running before export." >&2
    exit 1
  fi
done

source_root="$(realpath -e -- "$source_root")"
mkdir -p "$backup_root"
backup_root="$(realpath -e -- "$backup_root")"
case "$backup_root/" in
  "$source_root/"*)
    echo "The backup directory must be outside the application source directory." >&2
    exit 1
    ;;
esac

for state_path in backend/storage backend/scripts deploy/astrbot-data; do
  if [[ -L "$source_root/$state_path" ]]; then
    echo "Resolve the state directory symlink before exporting: $state_path" >&2
    exit 1
  fi
done

state_bytes="$(du -sb \
  "$source_root/backend/storage" \
  "$source_root/backend/scripts" \
  "$source_root/deploy/astrbot-data" | awk '{ total += $1 } END { printf "%.0f", total }')"
free_bytes="$(df -PB1 "$backup_root" | awk 'NR == 2 { print $4 }')"
required_bytes=$(( state_bytes * 2 + 2 * 1024 * 1024 * 1024 ))
if (( free_bytes < required_bytes )); then
  echo "Insufficient backup space: available=$free_bytes bytes, required=$required_bytes bytes." >&2
  echo "Choose a writable backup disk using MOYIN_BACKUP_ROOT; no services were stopped." >&2
  exit 1
fi

bundle_dir="$backup_root/migration-$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -m 700 "$bundle_dir"
echo "Preparing rehearsal bundle: $bundle_dir"
echo "State snapshot size before compression: $state_bytes bytes"

# Capture effective Compose overrides without printing credentials.
docker inspect --format '{{json .Config.Env}}' "$backend_id" \
  > "$bundle_dir/backend-effective-env.json"
docker exec "$astrbot_id" python -c \
  'import astrbot; print(astrbot.__version__)' \
  > "$bundle_dir/astrbot-version.txt"

# Export deployed frontend assets, rather than an unverified host-side build.
docker cp "$frontend_id:/usr/share/nginx/html/." - \
  > "$bundle_dir/frontend-dist.tar"

# Export the exact running AstrBot source and bundled dashboard, excluding data
# and container-specific installed packages. The new host installs dependencies.
docker exec -i "$astrbot_id" python - \
  > "$bundle_dir/astrbot-source.tar.gz" <<'PY'
import sys
import tarfile
from pathlib import Path, PurePosixPath

root = Path('/AstrBot')
if not (root / 'main.py').is_file():
    raise SystemExit('Expected AstrBot source under /AstrBot')

excluded = {'.git', '.venv', '.local', 'node_modules', '__pycache__', '.pytest_cache', '.ruff_cache'}


def include_source(member):
    parts = PurePosixPath(member.name).parts
    if (parts and parts[0] == 'data') or any(part in excluded for part in parts):
        return None
    return member


with tarfile.open(fileobj=sys.stdout.buffer, mode='w|gz') as archive:
    archive.add(root, arcname='.', filter=include_source)
PY

tar -C "$source_root" \
  --exclude='.git' \
  --exclude='.venv' \
  --exclude='.local' \
  --exclude='.runtime' \
  --exclude='node_modules' \
  --exclude='__pycache__' \
  --exclude='.pytest_cache' \
  --exclude='.ruff_cache' \
  --exclude='*.egg-info' \
  --exclude='./backend/storage' \
  --exclude='./backend/scripts' \
  --exclude='./deploy/astrbot-data' \
  -czf "$bundle_dir/app-source.tar.gz" .

# Validate online exports before interrupting either writer.
tar -tf "$bundle_dir/frontend-dist.tar" >/dev/null
tar -tzf "$bundle_dir/astrbot-source.tar.gz" >/dev/null
tar -tzf "$bundle_dir/app-source.tar.gz" >/dev/null

echo "Stopping only the old backend and AstrBot for the state snapshot."
resume_required=1
dc stop -t 60 backend astrbot
for container_id in "$backend_id" "$astrbot_id"; do
  if [[ "$(docker inspect --format '{{.State.Running}}' "$container_id")" != false ]]; then
    echo "A state writer is still running; refusing to copy live SQLite files." >&2
    exit 1
  fi
done

# Keep the entire storage trees, including SQLite WAL files, in one cold copy.
tar -C "$source_root" -cf "$bundle_dir/state.tar" \
  backend/storage \
  backend/scripts \
  deploy/astrbot-data

dc start --wait --wait-timeout 180 backend astrbot >/dev/null
resume_required=0
echo "Old backend is healthy and AstrBot is running. Compression can proceed."

gzip -1 "$bundle_dir/state.tar"
gzip -t "$bundle_dir/state.tar.gz"

(
  cd "$bundle_dir"
  sha256sum \
    app-source.tar.gz \
    astrbot-source.tar.gz \
    astrbot-version.txt \
    backend-effective-env.json \
    frontend-dist.tar \
    state.tar.gz \
    > SHA256SUMS
)

printf '%s\n' "$bundle_dir" > "$backup_root/user-migration-latest.txt"
dc ps
echo "Bundle complete: $bundle_dir"
echo "This is a rehearsal snapshot. A final snapshot is required before cutover."
echo "Keep messaging platforms disabled on the new copy until the old bot is stopped."
