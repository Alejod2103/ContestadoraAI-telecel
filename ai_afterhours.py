#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, sys, json, hashlib, subprocess, datetime, time, uuid, urllib.request, urllib.error
# --- BOOT MARK: deja huella al cargar el módulo ---
try:
    import datetime as _dt
    with open("/var/log/telecel/agi.log", "a", encoding="utf-8") as _f:
        _f.write(f"[{_dt.datetime.utcnow():%Y-%m-%d %H:%M:%S}] BOOT ai_afterhours.py\n")
except Exception:
    pass

# ========= CONFIG =========
OPENAI_API_KEY = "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"      # <---- PÉGALA AQUÍ
VOICE          = "shimmer"
MODEL_TTS      = "gpt-4o-mini-tts"
MODEL_STT      = "gpt-4o-mini-transcribe"
MODEL_CHAT     = "gpt-4o-mini"

OFFICE_WAV     = "/var/lib/asterisk/sounds/fx/office_loop.wav"  # loop
TYPING_WAV     = "/var/lib/asterisk/sounds/fx/typing1.wav"      # ráfagas
BG_GAIN        = 0.18                                           # -11.5 dB aprox
TYPING_GAIN    = 0.08                                           # -15 dB aprox
TYPING_DUR     = 0.25                                           # “tap” corto
FX_ON          = True     # se puede apagar rápido


SOUNDS_DIR     = "/var/lib/asterisk/sounds"
CACHE_DIR      = os.path.join(SOUNDS_DIR, "tts-cache")
REC_DIR        = "/var/spool/asterisk/recordings/telecel"
LOG_FILE       = "/var/log/telecel/agi.log"

GREETING_TEXT    = ("Hola, gracias por llamar a Telecel Contact Center. Soy Lucía, asistente virtual. "
                    "Estamos fuera de horario; con gusto tomo sus datos para que un agente le devuelva la llamada. "
                    "¿Me dice su nombre, por favor?")
MAX_TURNS      = 6               # tope de turnos de conversación
RECORD_TIMEOUT_MS = 3300         # ms
RECORD_SILENCE    = 1200         # s= silencio en centésimas (9 = ~0.9s)
MIN_AUDIO_BYTES   = 900         # para descartar vacíos
PHONE_TIMEOUT_MS = 7000     # más margen para dictar 10 dígitos
PHONE_SILENCE    = 1200     # silencio un pelín más largo (ms)
FX_MIN_CHARS     = 80       # FX sólo en frases largas (saludo / resumen)

# Pitch “femenino” suave (sin cambiar velocidad)
PITCH_SEMITONES  = 1.8

# Estado / campos que vamos a reunir
state = {
    "name": None,
    "phone_confirmed": False,
    "phone": None,
    "reason": None,
    "callback": None,       # "YYYY-MM-DD HH:MM"
    "done": False
}

SYSTEM_PROMPT = (
    "Eres un agente virtual de Telecel (fuera de horario). Hablas español latino, tono cálido y profesional. "
    "Objetivo: recoger 1) nombre, 2) mejor número, 3) motivo (internet/TV/cambiar), 4) casa o negocio, "
    "5) correo (opcional), 6) ventana de preferencia (opcional). "
    "Haz preguntas de una en una; confirma entendidos, sé paciente con números. "
    "Dispones de callback_timing según el horario local (America/New_York): 'mismo_dia' (mañana) o 'proxima_mañana' (noche). "
    "Siempre responde en JSON EXACTO con esta forma y sin texto adicional:\n"
    "{\n"
    '  "say": "frase que dirás al cliente",\n'
    '  "update": {\n'
    '    "name": null | "texto",\n'
    '    "phone": null | "solo_dígitos",\n'
    '    "reason": null | "internet" | "tv" | "cambiar",\n'
    '    "service_type": null | "casa" | "negocio",\n'
    '    "email": null | "correo",\n'
    '    "callback_window": null | "mañana" | "tarde" | "cualquier hora",\n'
    '    "phone_confirmed": true | false,\n'
    '    "done": true | false\n'
    "  }\n"
    "}\n"
    "Guión base: introduce Telecel, pide nombre; pide número; pide motivo; pide casa/negocio; ofrece correo opcional; "
    "lee resumen para confirmar; informa del callback según callback_timing y pide ventana opcional; cierra cortésmente."
)


# Zona horaria callback y lógica
CALLBACK_TZ   = "America/New_York"
MORNING_FROM  = (6,  0)   # 06:00
MORNING_TO    = (11, 59)  # 11:59

# ========= utils & logging / AGI I/O =========
def now():
    import datetime
    return datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

def agi_verbose(msg, lvl=1):
    try:
        m = str(msg).replace("\n", "\\n")
        sys.stdout.write(f'VERBOSE "{m}" {lvl}\n')
        sys.stdout.flush()
        sys.stdin.readline()
    except Exception:
        pass

def flog(msg: str):
    """Log SOLO a archivo (seguro incluso antes de leer cabecera AGI)."""
    try:
        import os
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{now()}] {msg}\n")
    except Exception:
        pass

def log(msg: str, lvl: int = 1):
    """Log a archivo y, si ya hay handshake AGI, también VERBOSE al CLI."""
    flog(msg)
    if agi_ready:
        try:
            import sys
            sys.stdout.write(f'VERBOSE "{msg}" {lvl}\n')
            sys.stdout.flush()
            sys.stdin.readline()  # consumir respuesta AGI
        except Exception:
            pass

def es_now():
    # hora actual en America/New_York para decidir timing
    try:
        import zoneinfo
        tz = zoneinfo.ZoneInfo(CALLBACK_TZ)
        return datetime.datetime.now(tz)
    except Exception:
        # fallback UTC
        return datetime.datetime.utcnow()

def resolve_callback_timing(dt_local):
    hhmm = dt_local.hour * 60 + dt_local.minute
    m_from = MORNING_FROM[0]*60 + MORNING_FROM[1]
    m_to   = MORNING_TO[0]*60 + MORNING_TO[1]
    return "mismo_dia" if (m_from <= hhmm <= m_to) else "proxima_mañana"


def normalize_phone(s):
    digits = "".join(ch for ch in s if ch.isdigit())
    # 10+ dígitos: mantenlo, si no hay, devuelve ""
    return digits if len(digits) >= 7 else ""


def agi_readline():
    return sys.stdin.readline()

def read_agi_header():
    """Lee cabecera AGI completa y la devuelve como lista de líneas crudas."""
    header = []
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        header.append(line.rstrip("\r\n"))
        if line.strip() == "":     # acepta \n o \r\n
            break
    return header

def agi_cmd(cmd):
    sys.stdout.write(cmd + "\n")
    sys.stdout.flush()
    resp = sys.stdin.readline().strip()
    log(f"AGI << {cmd} >> resp: {resp}")
    return resp

def agi_answer():
    return agi_cmd("ANSWER")

def agi_hangup():
    return agi_cmd("HANGUP")

def agi_stream_file(rel_no_ext):
    # rel_no_ext: ruta relativa sin extensión desde sounds/
    return agi_cmd(f'STREAM FILE {rel_no_ext} ""')

def agi_record_wav(basepath_no_ext, timeout_ms=8000, silence=3, beep=True):
    """
    RECORD FILE <file> <format> <escape_digits> <timeout> [offset] [BEEP] [s=<silence>]
    Devuelve ruta absoluta del WAV o None si vacío
    """
    args = [f'RECORD FILE {basepath_no_ext} wav "" {timeout_ms} 0']
    if beep:
        args.append("BEEP")
    args.append(f"s={silence}")
    cmd = " ".join(args)
    resp = agi_cmd(cmd)
    log(f"AGI RECORD resp: {resp}")
    wav = basepath_no_ext + ".wav"
    if os.path.exists(wav):
        try:
            if os.path.getsize(wav) >= MIN_AUDIO_BYTES:
                return wav
        except Exception:
            pass
    return None

# ========= HTTP helpers =========
def http_json(url, payload):
    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return json.loads(resp.read().decode("utf-8"))

def expecting_phone(state: dict) -> bool:
    return bool(state.get("name")) and not state.get("phone")

def http_post_multipart(url, fields, files):
    """
    fields: dict texto
    files:  dict nombre -> (filename, binary_bytes, content_type)
    """
    boundary = "----AGIForm" + uuid.uuid4().hex
    body = []

    def add_line(s): body.append(s.encode("utf-8"))
    def add_bytes(b): body.append(b)

    for k, v in fields.items():
        add_line(f"--{boundary}\r\n")
        add_line(f'Content-Disposition: form-data; name="{k}"\r\n\r\n')
        add_line(f"{v}\r\n")

    for field, (filename, blob, ctype) in files.items():
        add_line(f"--{boundary}\r\n")
        add_line(f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n')
        add_line(f"Content-Type: {ctype}\r\n\r\n")
        add_bytes(blob); add_line("\r\n")

    add_line(f"--{boundary}--\r\n")
    body_bytes = b"".join(body)

    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=90) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return resp.read().decode("utf-8")

# ========= TTS / STT / CHAT =========
def sha1(s):
    return hashlib.sha1(s.encode("utf-8")).hexdigest()

def tts_wav(text):
    """Devuelve WAV bytes desde OpenAI TTS."""
    url = "https://api.openai.com/v1/audio/speech"
    payload = {"model": MODEL_TTS, "voice": VOICE, "input": text, "format": "wav"}
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {OPENAI_API_KEY}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        return urllib.request.urlopen(req, timeout=60).read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"TTS HTTPError {e.code}: {e.read().decode('utf-8','ignore')}")
    except Exception as e:
        raise RuntimeError(f"TTS error: {e}")



def prewarm_greeting():
    try:
        key_src = f"{MODEL_TTS}|{VOICE}|{GREETING_TEXT}" + ("|fx" if (FX_ON and len(GREETING_TEXT)>80) else "")
        key = hashlib.sha1(key_src.encode("utf-8")).hexdigest()
        final_ulaw = os.path.join(CACHE_DIR, f"{key}.ulaw")
        if not os.path.exists(final_ulaw):
            log("TTS: prewarm saludo…")
            wav_bytes = tts_wav(GREETING_TEXT)
            dry_ulaw = save_wav_to_ulaw(wav_bytes, key)
            if FX_ON and len(GREETING_TEXT)>80:
                if not mix_fx(dry_ulaw, final_ulaw):
                    subprocess.run(["cp","-f", dry_ulaw, final_ulaw], check=False)
            else:
                subprocess.run(["cp","-f", dry_ulaw, final_ulaw], check=False)
    except Exception as e:
        log(f"TTS prewarm error: {e}")



def save_wav_to_ulaw(wav_bytes: bytes, key: str) -> str:
    """Convierte el WAV recibido en uLaw 8k mono, con pitch opcional."""
    tmp_in  = f"/tmp/tts_{key}.wav"
    tmp_adj = f"/tmp/tts_{key}_adj.wav"   # pitch-adjusted
    out_ulaw= os.path.join(CACHE_DIR, f"{key}.ulaw")

    with open(tmp_in, "wb") as f:
        f.write(wav_bytes)

    # Pitch up sin cambiar duración (asetrate + atempo)
    # Nota: PITCH_SEMITONES=0 → se omite
    if PITCH_SEMITONES and PITCH_SEMITONES > 0:
        ratio = 2 ** (PITCH_SEMITONES/12.0)
        cmd_pitch = [
            "ffmpeg","-y","-hide_banner","-loglevel","error","-i", tmp_in,
            "-af", f"asetrate=sr*{ratio},atempo=1/{ratio}",
            tmp_adj
        ]
        try:
            subprocess.run(cmd_pitch, check=True)
            src_for_ulaw = tmp_adj
        except Exception:
            src_for_ulaw = tmp_in
    else:
        src_for_ulaw = tmp_in

    # A PCM 16-bit mono 8k y luego a uLaw 8k
    cmd_ulaw = [
        "ffmpeg","-y","-hide_banner","-loglevel","error",
        "-i", src_for_ulaw,
        "-ar","8000","-ac","1","-f","mulaw", out_ulaw
    ]
    subprocess.run(cmd_ulaw, check=True)

    try: os.remove(tmp_in)
    except: pass
    try: os.remove(tmp_adj)
    except: pass
    return out_ulaw



def mix_fx(ulaw_in: str, out_ulaw: str) -> bool:
    """Mezcla voz (u-law) con office loop + tap de tecleo y escribe u-law 8k.
       Devuelve True si salió bien, False si fallback a voz seca."""
    if not FX_ON:
        return False
    if not (os.path.exists(OFFICE_WAV) and os.path.exists(TYPING_WAV)):
        return False
    try:
        import uuid
        ulaw_bytes = os.path.getsize(ulaw_in)
        dur = max(0.5, min(6.0, ulaw_bytes / 8000.0))  # segundos (u-law 8k ~ 8000 B/s)
        base = os.path.join("/tmp", f"mix_{uuid.uuid4().hex}")
        v_pcm   = base + "_v.wav"
        off_pcm = base + "_off.wav"
        tap_pcm = base + "_tap.wav"
        mixed   = base + "_mix.wav"

        # 1) Voz u-law -> PCM 8k mono
        subprocess.run([
            "ffmpeg","-y","-hide_banner","-loglevel","error",
            "-f","mulaw","-ar","8000","-ac","1","-i", ulaw_in,
            "-ar","8000","-ac","1", v_pcm
        ], check=True)

        # 2) Office: loop infinito pero recortamos a dur+0.2
        subprocess.run([
            "ffmpeg","-y","-hide_banner","-loglevel","error",
            "-stream_loop","-1","-t", f"{dur+0.2:.2f}",
            "-i", OFFICE_WAV, "-ar","8000","-ac","1", off_pcm
        ], check=True)

        # 3) Typing: ráfaga corta al inicio
        subprocess.run([
            "ffmpeg","-y","-hide_banner","-loglevel","error",
            "-i", TYPING_WAV, "-t", f"{TYPING_DUR:.2f}",
            "-ar","8000","-ac","1", tap_pcm
        ], check=True)

        # 4) Mezcla: voz (1.0) + fondo (BG_GAIN) + tap typing (TYPING_GAIN)
        flt = (
            f"[0:a]volume=1.0[v];"
            f"[1:a]volume={BG_GAIN}[bg];"
            f"[2:a]volume={TYPING_GAIN}[tap];"
            f"[v][bg]amix=inputs=2:duration=first:dropout_transition=2[m1];"
            f"[m1][tap]amix=inputs=2:duration=first:dropout_transition=2[out]"
        )
        subprocess.run([
            "ffmpeg","-y","-hide_banner","-loglevel","error",
            "-i", v_pcm, "-i", off_pcm, "-i", tap_pcm,
            "-filter_complex", flt, "-map","[out]",
            "-ar","8000","-ac","1", mixed
        ], check=True, timeout=8)

        # 5) PCM -> u-law
        subprocess.run([
            "ffmpeg","-y","-hide_banner","-loglevel","error",
            "-i", mixed, "-ar","8000","-ac","1","-f","mulaw", out_ulaw
        ], check=True)

        # limpieza
        for p in (v_pcm, off_pcm, tap_pcm, mixed):
            try: os.remove(p)
            except: pass

        # validación mínima (no vacío y tamaño razonable vs la voz seca)
        return os.path.getsize(out_ulaw) > max(256, int(0.5 * ulaw_bytes))

    except subprocess.TimeoutExpired:
        log("TTS: mix timeout — usando voz seca.")
        return False
    except Exception as e:
        log(f"TTS: mix error: {e} — fallback a voz seca.")
        return False


def speak(text: str):
    import hashlib, shutil
    # cache key distinta si lleva FX
    use_fx = FX_ON and len(text) > 80
    key_src = f"{MODEL_TTS}|{VOICE}|{text}" + ("|fx" if use_fx else "")
    key = hashlib.sha1(key_src.encode("utf-8")).hexdigest()
    final_ulaw = os.path.join(CACHE_DIR, f"{key}.ulaw")

    if os.path.exists(final_ulaw):
        agi_cmd(f'STREAM FILE tts-cache/{key} ""')
        return

    # 1) pide WAV a OpenAI
    wav_bytes = tts_wav(text)

    # 2) convierte a u-law (con pitch si definiste PITCH_SEMITONES>0)
    dry_ulaw = save_wav_to_ulaw(wav_bytes, key)

    # 3) intenta FX si corresponde
    if use_fx:
        ok = mix_fx(dry_ulaw, final_ulaw)
        if not ok:
            # fallback: copia voz seca
            subprocess.run(["cp","-f", dry_ulaw, final_ulaw], check=False)
    else:
        subprocess.run(["cp","-f", dry_ulaw, final_ulaw], check=False)

    agi_cmd(f'STREAM FILE tts-cache/{key} ""')


def stt_transcribe(wav_path):
    with open(wav_path, "rb") as f:
        audio = f.read()
    url = "https://api.openai.com/v1/audio/transcriptions"
    fields = {"model": MODEL_STT, "response_format": "text"}
    files = {"file": (os.path.basename(wav_path), audio, "audio/wav")}
    try:
        out = http_post_multipart(url, fields, files)
        return out.strip()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"STT HTTPError {e.code}: {e.read().decode('utf-8','ignore')}")
    except Exception as e:
        raise RuntimeError(f"STT error: {e}")

def chat_reply(state, caller_id, user_text) -> dict:
    # contexto para el modelo
    local = es_now()
    callback_timing = resolve_callback_timing(local)
    user_context = {
        "caller_id": caller_id or "",
        "callback_timing": callback_timing,
        "known": state
    }

    messages = [
        {"role":"system","content": SYSTEM_PROMPT},
        {"role":"user","content": f"Contexto: {json.dumps(user_context, ensure_ascii=False)}"},
        {"role":"user","content": user_text}
    ]

    payload = {"model": MODEL_CHAT, "messages": messages, "temperature": 0.25}
    data = http_json("https://api.openai.com/v1/chat/completions", payload)
    raw = data["choices"][0]["message"]["content"].strip()
    try:
        return json.loads(raw)
    except Exception:
        # si no vino JSON perfecto, mínimo devuelve “say”
        return {"say": raw, "update": {}}

def apply_update(state, upd, caller_id):
    if not upd: return
    if "name" in upd and upd["name"]:
        state["name"] = upd["name"].strip()

    if "phone" in upd and upd["phone"]:
        p = normalize_phone(upd["phone"])
        if p: state["phone"] = p

    if not state.get("phone") and caller_id:
        # si el usuario dice “es este número”, usamos caller_id saneado
        p = normalize_phone(caller_id)
        if p: state["phone"] = p

    if "phone_confirmed" in upd:
        state["phone_confirmed"] = bool(upd["phone_confirmed"])

    if "reason" in upd and upd["reason"]:
        state["reason"] = upd["reason"].strip().lower()

    if "service_type" in upd and upd["service_type"]:
        state["service_type"] = upd["service_type"].strip().lower()

    if "email" in upd and upd["email"]:
        state["email"] = upd["email"].strip()

    if "callback_window" in upd and upd["callback_window"]:
        state["callback_window"] = upd["callback_window"].strip().lower()

    if "done" in upd:
        state["done"] = bool(upd["done"])

# ========= MAIN =========
def ensure_dirs():
    os.makedirs(CACHE_DIR, exist_ok=True)
    os.makedirs(REC_DIR, exist_ok=True)

def main():
    flog("BOOT ai_afterhours.py: main() start")

    # 1) Leer cabecera AGI y mostrarla
    hdr = read_agi_header()
    log(f"AGI HEADER lines={len(hdr)}")
    if hdr:
        log(f"AGI HEADER tail: {hdr[-3:]}")

    # 2) Preparar carpetas
    os.makedirs(CACHE_DIR, exist_ok=True)
    os.makedirs(REC_DIR,   exist_ok=True)

    # (opcional) precarga TTS en cache si lo usas
    try:
        prewarm_greeting()
    except Exception as e:
        log(f"prewarm_greeting WARN: {e}")

    # 3) Validación de API
    if not OPENAI_API_KEY or OPENAI_API_KEY.startswith("sk-PEGA"):
        log("ERROR: falta OPENAI_API_KEY")
        return

    # 4) Contestar
    log("About to ANSWER")
    agi_answer()
    log("ANSWER OK")

    caller_id = os.environ.get("agi_callerid", "")
    local_now = es_now()
    timing = resolve_callback_timing(local_now)

    state = {
        "name": None, "phone_confirmed": False, "phone": None,
        "reason": None, "service_type": None, "email": None,
        "callback_window": None, "done": False
    }

    # 5) Saludo
    try:
        log("Saludando…")
        speak(GREETING_TEXT)
        log("Saludo OK")
    except Exception as e:
        log(f"ERROR TTS saludo: {e}")
        agi_stream_file("beep")

    turns = 0
    try:
        speak(GREETING_TEXT)
    except Exception as e:
        log(f"ERROR TTS saludo: {e}")
    agi_stream_file("beep")

# ===== BUCLE PRINCIPAL =====
while turns < MAX_TURNS and not state["done"]:
    turns += 1
    base = os.path.join(REC_DIR, f"turn_{int(time.time())}")

    # ⬇️ AQUÍ va la selección del timeout según lo que esperamos
    if expecting_phone(state):
        wav = agi_record_wav(
            base,
            timeout_ms=PHONE_TIMEOUT_MS,   # sólo cuando pedimos número
            silence=PHONE_SILENCE,
            beep=(turns == 1)              # beep sólo en el 1er turno
        )
    else:
        wav = agi_record_wav(
            base,
            timeout_ms=RECORD_TIMEOUT_MS,  # lo que ya usabas para frases
            silence=RECORD_SILENCE,
            beep=(turns == 1)
        )

    # si no hubo audio, pedimos repetir y vamos al siguiente turno
    if not wav:
        speak("¿Podrías repetir, por favor?")
        continue

    # ----- Transcribir -----
    try:
        user_text = stt_transcribe(wav)
        if not user_text:
            speak("No te escuché bien, ¿me repites por favor?")
            continue
    except Exception as e:
        log(f"ERROR STT: {e}")
        speak("Tuvimos un problema al escuchar. ¿Puedes intentar de nuevo?")
        continue

    # (opcional) pequeño “Entendido…” sólo si NO estamos pidiendo número
    if turns > 1 and len(user_text) > 6 and not expecting_phone(state):
        try: speak("Entendido…")
        except: pass

    # ----- Llamada al modelo + update de estado -----
    try:
        obj = chat_reply(state, caller_id, user_text)
        say = obj.get("say","").strip() or "Gracias. ¿Podrías confirmar, por favor?"
        apply_update(state, obj.get("update", {}), caller_id)
    except Exception as e:
        log(f"ERROR CHAT: {e}")
        speak("Tuvimos un problema generando la respuesta. Gracias por tu paciencia.")
        break

    # ----- Responder -----
    try:
        speak(say)
    except Exception as e:
        log(f"ERROR TTS reply: {e}")
        agi_stream_file("beep")

    # Cierre
    try:
        if timing == "mismo_dia":
            speak("¡Listo! Gracias por llamar. Un especialista de Telecel le contactará hoy mismo. ¡Hasta luego!")
        else:
            speak("¡Listo! Gracias por llamar. Un especialista de Telecel le contactará mañana por la mañana. ¡Hasta luego!")
    except Exception as e:
        log(f"Cierre WARN: {e}")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        try: agi_verbose(f"FATAL: {e}")
        except: pass
        try:
            import traceback, sys
            tb = "".join(traceback.format_exception(*sys.exc_info()))
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(f"[{now()}] FATAL: {e}\n{tb}\n")
        except: pass
        try: agi_hangup()
        except: pass
