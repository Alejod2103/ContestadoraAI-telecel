#!/usr/bin/env bash
set -euo pipefail

TTS_BIN="/usr/local/bin/tts_openai.sh"
ASR_BIN="/usr/local/bin/asr_openai.sh"
REC_DIR="/var/spool/asterisk/recordings/telecel"
VOICE="alloy"
mkdir -p "$REC_DIR"

agi_read(){ IFS= read -r REPLY || true; }
agi_cmd(){ printf '%s\r\n' "$*"; agi_read; }

say(){
  local text="$1" base
  base="$("$TTS_BIN" "$text" "$VOICE" 2>/dev/null || true)"
  if [[ -n "$base" ]]; then agi_cmd "STREAM FILE $base \"\""; else agi_cmd "STREAM FILE beep \"\""; fi
}

agi_cmd 'VERBOSE "afterhours AGI up" 1'
agi_cmd 'ANSWER'
agi_cmd 'SET VARIABLE CHANNEL(language) es'

say "Hola, soy el asistente virtual de Telecel. Dime tu nombre después del tono."
agi_cmd 'STREAM FILE beep ""'

file="$REC_DIR/name_$(date +%s)"
agi_cmd "EXEC Record ${file}:wav,,6"

if [[ -s "${file}.wav" ]]; then nombre="$("$ASR_BIN" "${file}.wav" 2>/dev/null || true)"; else nombre=""; fi
[[ -z "${nombre}" ]] && nombre="cliente"

say "Gracias, ${nombre}. Buenas noches."
agi_cmd 'HANGUP'
