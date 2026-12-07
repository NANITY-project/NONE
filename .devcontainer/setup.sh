#!/usr/bin/env bash
# Runs once when the Codespace is created: kit tooling (uv, harbor), the kit itself, Ollama, Caddy.
set -uo pipefail
sudo apt-get update -qq && sudo apt-get install -y -qq zstd >/dev/null
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv tool install harbor==0.20.0 --with websockets
[ -d "$HOME/ple" ] || git clone --depth 1 https://github.com/google-research/ple "$HOME/ple"
pip install -q -r requirements-dev.txt pint==0.24.4 openpyxl==3.1.5 pyyaml
curl -fsSL https://ollama.com/install.sh | sh
curl -fsSL "https://caddyserver.com/api/download?os=linux&arch=amd64" -o /tmp/caddy \
  && sudo install -m 755 /tmp/caddy /usr/local/bin/caddy
echo "--- versions"; docker --version; uv --version; harbor --version 2>/dev/null; caddy version; ollama --version
