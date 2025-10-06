#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, sys, json, shlex, traceback, subprocess
from datetime import datetime, timezone

# ==== Rutas de log ====
LOG_DIR   = "/var/log/telecel"
AGI_LOG   = os.path.join(LOG_DIR, "agi.log")
TTS_BIN   = "/usr/local/bin/tts_openai.sh"   # wrapper TTS (si no existe, lo registramos en log)
BEEP_FILE = "beep"                           # prueba de audio: beep.gsm del propio Asterisk

os.makedirs(LOG_DIR, exist_ok=True)

def now():
    return datetime.now(timezone.utc).isoformat()

def log(msg):
    """Log a archivo (y flush inmediato)."""
    try:
        with open(AGI_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{now()}] {msg}\n")
    except Exception:
        # Último recurso: stderr
        sys.stderr.write(f"[{now()}] LOG-FAIL {msg}\n")

def die(code=0):
    """Salir sin reventar el canal."""
    try:
        sys.stdout.flush()
    except Exception:
        pass
    sys.exit(code)

def agi_verbose(agi, msg):
    """VERBOSE en CLI + archivo."""
    log(f"AGI VERBOSE: {msg}")
    try:
        agi.verbose(str(msg))
    except Exception as e:
        log(f"AGI VERBOSE ERROR: {e}")

def run_tts(text, voice="alloy", timeout=30):
    """
    Llama al wrapper TTS. 
    Espera que imprima por stdout una ruta relativa reproducible por Playback/STREAM FILE
    (ej. 'tts-cache/abcdef12...'), idealmente SIN extensión.
    """
    if not os.path.isfile(TTS_BIN):
        return (False, f"TTS BIN NOT FOUND: {TTS_BIN}", None)

    cmd = [TTS_BIN, text, voice]
    log(f"TTS RUN: {' '.join(shlex.quote(x) for x in cmd)}")

    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
        out = (p.stdout or "").strip()
        err = (p.stderr or "").strip()
        log(f"TTS RC={p.returncode} OUT='{out[:200]}' ERR='{err[:400]}'")

        if p.returncode != 0:
            return (False, f"TTS ERROR rc={p.returncode} :: {err or 'no-stderr'}", None)

        if not out:
            return (False, "TTS ERROR: salida vacía", None)

        # Si el wrapper devolvió un path con extensión, Playback/STREAM FILE requiere sin extensión
        base = out
        if base.endswith(".ulaw"): base = base[:-5]
        if base.endswith(".wav"):  base = base[:-4]

        # Validación opcional: que el .ulaw exista
        ulaw = os.path.join("/usr/share/asterisk/sounds", f"{base}.ulaw")
        wav  = os.path.join("/usr/share/asterisk/sounds", f"{base}.wav")
        exists = os.path.isfile(ulaw) or os.path.isfile(wav)
        log(f"TTS FILE CHECK: base='{base}' exists={exists} ulaw='{ulaw}' wav='{wav}'")

        return (True, "ok", base)

    except subprocess.TimeoutExpired:
        return (False, "TTS TIMEOUT", None)
    except Exception as e:
        return (False, f"TTS EXC: {type(e).__name__}: {e}", None)

def main():
    # Cargamos AGI con manejo de error explícito de import
    try:
        from asterisk.agi import AGI
    except Exception as e:
        log(f"IMPORT ERROR: asterisk.agi :: {type(e).__name__}: {e}")
        die(0)

    agi = AGI()

    # Log de cabecera con entorno AGI
    try:
        env = {k: v for k, v in agi.env.items()}
    except Exception:
        env = {}
    log(f"agi_request start env={json.dumps(env, ensure_ascii=False)}")
    agi_verbose(agi, "telecel_bot.py START")

    # ==== Paso 1: Answer ====
    try:
        agi.appexec("Answer", "")
        agi_verbose(agi, "ANSWER OK")
    except Exception as e:
        agi_verbose(agi, f"ANSWER ERROR: {e}")
        log(f"ANSWER ERROR: {traceback.format_exc()}")
        die(0)

    # ==== Paso 2: Prueba audio (beep) ====
    try:
        agi.appexec("Playback", BEEP_FILE)
        agi_verbose(agi, "BEEP OK")
    except Exception as e:
        agi_verbose(agi, f"PLAYBACK BEEP ERROR: {e}")
        log(f"PLAYBACK BEEP ERROR: {traceback.format_exc()}")

    # ==== Paso 3: Construir TTS y reproducir ====
    text = "Hola. Este es un diagnóstico del bot. Si escuchas este mensaje, el audio funciona. Gracias."
    ok, msg, base = run_tts(text, voice="alloy")
    if not ok:
        agi_verbose(agi, f"TTS FAIL: {msg}")
        log(f"TTS FAIL DETAIL: {msg}")
    else:
        try:
            # STREAM FILE <nombre_sin_extension> ""  ; (sin dígitos de escape)
            agi.stream_file(base, "")
            agi_verbose(agi, f"TTS PLAY OK base='{base}'")
        except Exception as e:
            agi_verbose(agi, f"TTS PLAY ERROR: {e}")
            log(f"TTS PLAY ERROR: base='{base}' :: {traceback.format_exc()}")

    # ==== Paso 4: Fin ====
    agi_verbose(agi, "telecel_bot.py END")
    die(0)

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        # Catch-all final con traceback completo
        tb = traceback.format_exc()
        log(f"FATAL: {type(e).__name__}: {e}\n{tb}")
        # Intento de VERBOSE si es posible (sin reventar)
        try:
            from asterisk.agi import AGI
            AGI().verbose(f"FATAL AGI: {type(e).__name__}: {e}")
        except Exception:
            pass
        die(0)
