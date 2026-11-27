#!/usr/bin/env bash
# Installa Ternary Bonsai 2.5 27B (PrismML, Apache 2.0) in models/ come "ternary-bonsai:27b".
# Usa l'Ollama incluso (lib/ollama, >= 0.40.14: legge il formato Q2_0 senza fork). Uso: ./build/install_bonsai.sh [file.gguf]
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
GGUF="${1:-$REPO/build/Ternary-Bonsai-2.5-27B-Q2_0.gguf}"
URL="https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/resolve/main/Ternary-Bonsai-2.5-27B-Q2_0.gguf"   # 7,67 GB
[ -f "$GGUF" ] || curl -L -f -C - -o "$GGUF" "$URL"
MF="$(mktemp)"; trap 'rm -f "$MF"' EXIT
cat > "$MF" <<EOF
FROM $GGUF
RENDERER qwen3.5
PARSER qwen3.5
PARAMETER temperature 1.0
PARAMETER top_p 0.95
PARAMETER top_k 20
EOF
export OLLAMA_HOST=127.0.0.1:11558 OLLAMA_MODELS="$REPO/models" OLLAMA_NO_CLOUD=1
"$REPO/lib/ollama/ollama" serve >/dev/null 2>&1 & PID=$!
trap 'kill $PID 2>/dev/null; rm -f "$MF"' EXIT
sleep 6
"$REPO/lib/ollama/ollama" create ternary-bonsai:27b -f "$MF"
