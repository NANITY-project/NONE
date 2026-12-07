#!/usr/bin/env bash
# Serve a Gemma model with Ollama behind the kit's Caddy auth gate, and write the key to ~/ple/local.env.
# usage: bash scripts/start-model.sh [model]      (default gemma4:e4b; try gemma4:26b only if RAM allows)
set -euo pipefail
MODEL="${1:-gemma4:e4b}"
export OLLAMA_CONTEXT_LENGTH="${OLLAMA_CONTEXT_LENGTH:-32768}" OLLAMA_NUM_PARALLEL=1 OLLAMA_KEEP_ALIVE=-1
pgrep -x ollama >/dev/null || (nohup ollama serve > "$HOME/ollama.log" 2>&1 &)
for _ in $(seq 1 30); do curl -sf http://127.0.0.1:11434/api/tags >/dev/null && break; sleep 1; done
ollama pull "$MODEL"
KEY="${MODEL_API_KEY:-$(openssl rand -hex 24)}"
echo "MODEL_API_KEY=$KEY" > "$HOME/ple/local.env"
export MODEL_API_KEY="$KEY" MODEL_SERVER=127.0.0.1:11434
pkill -x caddy 2>/dev/null || true
nohup caddy run --config "$HOME/ple/sample_submissions/local-model/host/Caddyfile" > "$HOME/caddy.log" 2>&1 &
sleep 3
echo "gate without key -> HTTP $(curl -s -o /dev/null -w '%{http_code}' http://localhost:8090/v1/models) (expect 401)"
echo "tool-call check (expect a bash call):"
curl -sN http://localhost:8090/v1/chat/completions -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"List the files in /app.\"}],\"tools\":[{\"type\":\"function\",\"function\":{\"name\":\"bash\",\"parameters\":{\"type\":\"object\",\"properties\":{\"command\":{\"type\":\"string\"}},\"required\":[\"command\"]}}}]}" \
  | grep -o '"name": *"bash"' | head -1 || echo "NO TOOL CALL: this model/template does not return tool calls"
echo "model: $MODEL   base url for the kit: http://localhost:8090/v1   key file: ~/ple/local.env"
