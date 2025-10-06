#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, sys, time, json, shlex, subprocess, pathlib

LOG = "/var/log/telecel/agi.log"
SOUNDS_DIR = "/var/lib/asterisk/sounds"
REC_DIR = "/var/spool/asterisk/recordings/telecel"
TTS = "/usr/local/bin/tts_openai.sh"
ASR = "/usr/local/bin/asr_openai.sh"

# ===== util =====
def log(msg):
    try:
        pathlib.Path(LOG).parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + str(msg) + "\n")
    except Exception:
        pass

def read_agi_env():
    env = {}
    while True:
        line = sys.stdin.readline()
        if not line: break
        line = line.strip()
        if line == "": break
        if ":" in line:
            k,v = line.split(":",1)
            env[k.strip()] = v.strip()
    return env

def agi(cmd):
    # cmd: string without trailing newline
    sys.stdout.write(cmd + "\n")
    sys.stdout.flush()
    # Read the response line (Asterisk AGI protocol)
    while True:
        line = sys.stdin.readline()
        if not line:
            return {"code": -1, "raw": ""}
        if line.startswith("HANGUP"):
            return {"code": -1, "raw": "HANGUP"}
        line = line.strip()
        if line.startswith("200 result=") or line.startswith("510"):
            return {"code": 0, "raw": line}

def stream_file(noext):
    # STREAM FILE <file> ""
    return agi(f'STREAM FILE {noext} ""')

def say_text_tts(text, voice="alloy"):
    # Llama tu TTS (echoa ruta relativa sin extensión: tts-cache/KEY)
    try:
        out = subprocess.check_output([TTS, text, voice], text=True).strip()
        # Acepta "tts-cache/xxxx" o "tts-cache/xxxx.ulaw" (nos quedamos sin extensión)
        noext = out.replace(".ulaw","").replace(".wav","").strip()
        log(f"TTS OUT={out} -> noext={noext}")
        return stream_file(noext)
    except subprocess.CalledProcessError as e:
        log(f"TTS ERROR: {e.returncode} {e.output}")
    except Exception as e:
        log(f"TTS EXC: {e}")
    return None

def record_wav(base, sec=6):
    """Graba WAV simple (sin BEEP ni s=) y devuelve la ruta completa."""
    pathlib.Path(REC_DIR).mkdir(parents=True, exist_ok=True)
    base_noext = os.path.join(REC_DIR, base)

    # Opcional: beep manual ANTES de grabar
    stream_file("beep")

    # RECORD FILE <file> <format> <escape_digits> <timeout_ms>
    timeout_ms = int(sec*1000)
    cmd = f'RECORD FILE {base_noext} wav "" {timeout_ms}'
    log(f"AGI> {cmd}")
    r = agi(cmd)
    log(f"AGI< {r["raw"] if r else "None"}')

    wav = base_noext + ".wav"
    if os.path.exists(wav):
        try:
            size = os.path.getsize(wav)
            log(f"REC size={size} bytes path={wav}")
            if size > 1500:
                return wav
        except Exception as e:
            log(f"REC stat EXC: {e}")

    return ""

def asr_transcribe(wav_path, lang="es"):
    try:
        out = subprocess.check_output([ASR, wav_path, lang], text=True).strip()
        # asr_openai.sh debe devolver una sola línea con texto limpio
        txt = out.strip().strip('"').strip()
        log(f"ASR TXT='{txt}'")
        return txt
    except subprocess.CalledProcessError as e:
        log(f"ASR ERROR: {e.returncode} {e.output}")
    except Exception as e:
        log(f"ASR EXC: {e}")
    return ""

def read_openai_key():
    # 1) var de entorno, 2) /etc/telecel/openai.key, 3) variable "sk=..." embebida
    k = os.getenv("OPENAI_API_KEY", "")
    if not k and os.path.exists("/etc/telecel/openai.key"):
        k = open("/etc/telecel/openai.key").read().strip()
    if k.startswith("sk-") or k.startswith("sk_pro"):
        return k
    # último recurso: variable local reemplazable:
    sk = "sk-PEGA_AQUI_TU_CLAVE"
    return sk

def llm_reply(prompt, system, max_tokens=120):
    key = read_openai_key()
    body = {
        "model": "gpt-4o-mini",
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "messages": [
            {"role":"system", "content": system},
            {"role":"user", "content": prompt}
        ]
    }
    try:
        curl = [
            "curl","-sS","-f",
            "-H", f"Authorization: Bearer {key}",
            "-H", "Content-Type: application/json",
            "-d", json.dumps(body),
            "https://api.openai.com/v1/chat/completions"
        ]
        out = subprocess.check_output(curl, text=True)
        data = json.loads(out)
        text = data["choices"][0]["message"]["content"]
        return text.strip()
    except subprocess.CalledProcessError as e:
        log(f"LLM curl ERROR: {e.returncode} {e.output}")
    except Exception as e:
        log(f"LLM EXC: {e}")
    return "Lo siento, tuve un problema técnico."

# ===== flujo principal =====
def main():
    env = read_agi_env()
    log(f"agi_env: {env}")

    agi("ANSWER")
    agi('SET VARIABLE CHANNEL(language) "es"')

    # saludo + pedir nombre
    say_text_tts("Hola, gracias por llamar. Soy la asistente virtual. ¿Me dices tu nombre, por favor?")
    wav = record_wav(f"name_{int(time.time())}", sec=6, silence=2)
    name = asr_transcribe(wav) if wav else ""
    if not name:
        say_text_tts("Perdona, no escuché tu nombre. Intentemos de nuevo: ¿cómo te llamas?")
        wav = record_wav(f"name_{int(time.time())}", sec=6, silence=2)
        name = asr_transcribe(wav) if wav else ""

    if not name:
        say_text_tts("Gracias por llamar. Vuelve a intentarlo más tarde. ¡Hasta luego!")
        agi("HANGUP")
        return

    # pedir motivo
    say_text_tts(f"Encantada, {name}. Cuéntame brevemente el motivo de tu llamada.")
    wav = record_wav(f"reason_{int(time.time())}", sec=10, silence=3)
    reason = asr_transcribe(wav) if wav else ""

    # si no entendió, despedida rápida
    if not reason:
        say_text_tts(f"Gracias, {name}. Te enviaremos un mensaje con el seguimiento. ¡Hasta luego!")
        agi("HANGUP")
        return

    # LLM: respuesta corta
    system = ("Eres una recepcionista telefónica profesional, breve y amable, en español. "
              "Es de noche (after hours). Responde en una o dos frases, "
              "indicando que fuera de horario tomas el recado y que seguiremos por WhatsApp o correo. "
              "No pidas datos sensibles; sólo confirma que tomas nota.")
    prompt = f"El cliente se llama {name}. Motivo de la llamada: {reason}."
    reply = llm_reply(prompt, system, max_tokens=90)

    say_text_tts(reply)
    say_text_tts("¿Puedo ayudarte con algo más?")
    wav = record_wav(f"more_{int(time.time())}", sec=6, silence=2)
    more = asr_transcribe(wav) if wav else ""

    if more and any(k in more.lower() for k in ["no", "nada", "gracias", "eso es todo"]):
        say_text_tts(f"Perfecto, {name}. Gracias por llamar. Te contactaremos en cuanto estemos en horario. ¡Hasta luego!")
    else:
        say_text_tts(f"De acuerdo, {name}. Dejé nota de tu solicitud. ¡Gracias por llamar!")

    agi("HANGUP")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FATAL: {e}")
        try:
            agi("HANGUP")
        except Exception:
            pass
