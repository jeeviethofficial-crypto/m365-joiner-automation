#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Use Node 24 LTS via nvm when available (n8n requires Node >= 24; avoid odd Node 25).
if [[ -s "${HOME}/.nvm/nvm.sh" ]]; then
  # shellcheck disable=SC1091
  source "${HOME}/.nvm/nvm.sh"
  nvm use 24 >/dev/null
fi

NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
if [[ "$NODE_MAJOR" -lt 24 ]]; then
  echo "Error: n8n requires Node.js >= 24. Found: $(node -v)" >&2
  exit 1
fi

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

export N8N_HOST="${N8N_HOST:-localhost}"
# Only accept connections from this computer (n8n's default is every network interface).
export N8N_LISTEN_ADDRESS="${N8N_LISTEN_ADDRESS:-127.0.0.1}"
export N8N_PORT="${N8N_PORT:-5678}"
export N8N_PROTOCOL="${N8N_PROTOCOL:-http}"
export N8N_API_BASE_URL="${N8N_API_BASE_URL:-http://localhost:8000}"
export N8N_BLOCK_ENV_ACCESS_IN_NODE="false"
export N8N_NODES_EXCLUDE='["n8n-nodes-base.executeCommand"]'
export N8N_USER_FOLDER="${N8N_USER_FOLDER:-${REPO_ROOT}/.n8n}"

exec "${REPO_ROOT}/node_modules/.bin/n8n" start
