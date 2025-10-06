#!/usr/bin/env python3
import os, sys, time, json, tempfile, subprocess, shlex
from asterisk.agi import AGI
import requests

# ========= CONFIG =========
SOUNDS_BASE = "/var/lib/asterisk/sounds"
FX_DIR = f"{SOUNDS_BASE}/fx"
OFFICE_LOOP = f"{FX_DIR}/office_loop.wav"
TYPING_1   = f"{FX_DIR}/typing1.wav"

CACHE_DIR = f"{SOUNDS_BASE}/tts-cache"
os.makedirs(CACHE_DIR, exist_ok=True)

# Play.ht
PLAYHT_API_KEY = os.getenv("PLAYHT_API_KEY", "")
PLAYHT_USER_ID = os.getenv("PLAYHT_USER_ID", "")
PLAYHT_VOICE_ID = os.getenv("PLAYHT_VOICE_ID", "en-US-JennyNeural")  # Cambia a la voz exacta que usarás

# OpenAI (solo para texto; puedes tenerlo ya configurado)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = "gpt-4o-mini"  # o el que uses para respuestas

# Endpoints Play.ht (ajusta si tu cuenta usa otros; revisa su doc)
PLAYHT_TTS_ENDPOINT = "https://api.play.ht/api/v2/tts"
PLAYHT_TTS_JOB      = "https://api.play.ht/api/v2/tts/{job_id}"

# ========= UTILS =========

def run(cmd):
    """Run shell command robustly."""
    p = subprocess.run(shlex.split(cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return p.returncode, p.stdout.decode("utf-8", "ignore"), p.stderr.decode("utf-8", "ignore")

def to_ulaw_8k(src_wav, out_ulaw):
    """WAV/MP3 -> ULAW 8k mono (con RIFF correcto si vienes de wav)."""
    cmd = f'ffmpeg -y -i "{src_wav}" -ac 1 -ar 8000 -c:a pcm_mulaw "{out_ulaw}"'
    rc, so, se = run(cmd)
    if rc != 0:
        raise RuntimeError(f"ffmpeg ulaw failed: {se}")

def mix_sfx(voice_wav, out_wav, office_vol=0.15, typing_gain=1.0):
    """
    voice_wav  : voz limpia 8k mono (o cualquier wav; convertimos internamente).
    out_wav    : archivo final WAV 8k mono con ambiente + typing al inicio.
    """
    # 1) Asegurar voice a 8k mono WAV PCM
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_wav = tmp.name
    rc, so, se = run(f'ffmpeg -y -i "{voice_wav}" -ac 1 -ar 8000 -c:a pcm_s16le "{tmp_wav}"')
    if rc != 0:
        raise RuntimeError(f"to 8k mono failed: {se}")

    # 2) Ambience: loop y corta al largo de la voz
    #  -stream_loop -1 para repetición, -shortest para recortar a voz
    # 3) Typing: lo mezclamos encima por los primeros ~0.6s (ajusta -t)
    # Usamos amix para suma simple; bajamos volumen del office loop
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as amb:
        amb_wav = amb.name
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as typ:
        typ_wav = typ.name

    # Preparar office loop a 8k y volumen reducido
    rc, so, se = run(
        f'ffmpeg -y -stream_loop -1 -i "{OFFICE_LOOP}" -t 60 -ac 1 -ar 8000 '
        f'-filter:a "volume={office_vol}" -c:a pcm_s16le "{amb_wav}"'
    )
    if rc != 0:
        raise RuntimeError(f"office prep failed: {se}")

    # Preparar typing (cortito al inicio), 0.7s por ejemplo
    rc, so, se = run(
        f'ffmpeg -y -i "{TYPING_1}" -ac 1 -ar 8000 -t 0.7 -filter:a "volume={typing_gain}" '
        f'-c:a pcm_s16le "{typ_wav}"'
    )
    if rc != 0:
        raise RuntimeError(f"typing prep failed: {se}")

    # Mezcla final: [ambience + voice], luego sumar typing encima al inicio
    # Para evitar desfasajes: primero amix(amb + voice), luego overlay typing
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as pre:
        pre_mix = pre.name

    # Mezcla ambiente + voz (recorta a la duración más corta: la voz)
    rc, so, se = run(
        f'ffmpeg -y -i "{amb_wav}" -i "{tmp_wav}" '
        f'-filter_complex "[0:a][1:a]amix=inputs=2:duration=shortest:dropout_transition=0" '
        f'-c:a pcm_s16le "{pre_mix}"'
    )
    if rc != 0:
        raise RuntimeError(f"amix amb+voice failed: {se}")

    # Superponer typing al inicio (overlay de audio)
    # Usamos amix con el typing y el pre_mix, recor tando con -shortest
    rc, so, se = run(
        f'ffmpeg -y -i "{pre_mix}" -i "{typ_wav}" '
        f'-filter_complex "[0:a][1:a]amix=inputs=2:duration=shortest:dropout_transition=0" '
        f'-c:a pcm_s16le "{out_wav}"'
    )
    if rc != 0:
        raise RuntimeError(f"overlay typing failed: {se}")

    # Limpieza
    for f in (tmp_wav, amb_wav, typ_wav, pre_mix):
        try: os.unlink(f)
        except: pass

def playht_tts(text, out_wav_path):
    """
    Llama a Play.ht y guarda la voz en WAV (cualquier sample rate).
    Luego tú lo pasas a 8k/mix con mix_sfx().
    Ajusta los campos según tu plan/voz (ver doc Play.ht).
    """
    if not (PLAYHT_API_KEY and PLAYHT_USER_ID):
        raise RuntimeError("PLAYHT_API_KEY / PLAYHT_USER_ID no configurados")

    headers = {
        "Authorization": f"Bearer {PLAYHT_API_KEY}",
        "X-User-Id": PLAYHT_USER_ID,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "text": text,
        "voice": PLAYHT_VOICE_ID,        # revisa el "voice" exacto en tu cuenta
        "output_format": "wav",          # o "mp3"
        "sample_rate": 24000,            # Play.ht generará 24k; luego convertimos
        "speed": 1.0
    }

    # 1) Crear job
    r = requests.post(PLAYHT_TTS_ENDPOINT, headers=headers, data=json.dumps(payload), timeout=60)
    if r.status_code not in (200, 201, 202):
        raise RuntimeError(f"Play.ht TTS failed: {r.status_code} {r.text}")
    job = r.json()
    job_id = job.get("id") or job.get("transcriptionId") or job.get("request_id")
    if not job_id:
        # Algunas cuentas devuelven audioUrl directo; soporta ambos casos
        audio_url = job.get("audioUrl") or job.get("audio_url")
        if audio_url:
            _download(audio_url, out_wav_path)
            return out_wav_path
        raise RuntimeError(f"No job id/audioUrl in response: {job}")

    # 2) Poll status
    status_url = PLAYHT_TTS_JOB.format(job_id=job_id)
    t0 = time.time()
    while True:
        r = requests.get(status_url, headers=headers, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"Play.ht job status failed: {r.status_code} {r.text}")
        data = r.json()
        if data.get("status") in ("complete", "completed", "done", "SUCCESS"):
            audio_url = data.get("audioUrl") or data.get("audio_url")
            if not audio_url:
                raise RuntimeError(f"Job ok sin audioUrl: {data}")
            _download(audio_url, out_wav_path)
            return out_wav_path
        if data.get("status") in ("failed", "error", "ERROR"):
            raise RuntimeError(f"Play.ht job failed: {data}")
        if time.time() - t0 > 120:
            raise RuntimeError(f"Play.ht job timeout: {data}")
        time.sleep(1.2)

def _download(url, out_path):
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(out_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)

def speak_with_sfx(text):
    """
    Genera voz (Play.ht), mezcla FX y devuelve ruta sin extensión
    lista para Asterisk STREAM FILE (ULAW 8k en CACHE_DIR).
    """
    # cache key por texto
    key = str(abs(hash("playht|" + text)))
    ulaw = os.path.join(CACHE_DIR, f"{key}.ulaw")
    if os.path.exists(ulaw) and os.path.getsize(ulaw) > 0:
        return ulaw[:-5]  # sin .ulaw

    with tempfile.TemporaryDirectory() as td:
        raw_wav = os.path.join(td, "playht.wav")
        mixed_wav = os.path.join(td, "mix.wav")

        try:
            playht_tts(text, raw_wav)
        except Exception as e:
            # Fallback opcional: usa tu TTS OpenAI si Play.ht falla
            # (asumiendo que tienes /usr/local/bin/tts_openai.sh)
            cmd = f'/usr/local/bin/tts_openai.sh "{text}"'
            rc, so, se = run(cmd)  # imprime ruta relativa tts-cache/xxxx.ulaw
            if rc == 0 and "tts-cache" in so:
                # Ya está en ULAW; devolver sin extensión:
                rel = so.strip()
                return os.path.join(SOUNDS_BASE, rel)[:-5]
            raise

        # Mezcla FX + voz y pasa a ULAW 8k
        mix_sfx(raw_wav, mixed_wav, office_vol=0.15, typing_gain=1.2)
        to_ulaw_8k(mixed_wav, ulaw)
        os.chown(ulaw, os.getuid(), os.getgid())
        return ulaw[:-5]  # sin extensión

# ========= AGI FLOW (mini) =========

def main():
    agi = AGI()
    agi.verbose("AI-Afterhours with Play.ht TTS and SFX", 1)

    # Contestar
    agi.answer()
    time.sleep(0.2)

    # Mensaje inicial (ejemplo)
    greet = ("Gracias por llamar. El call center está cerrado en este momento. "
             "Soy su asistente. ¿En qué puedo ayudarle?")
    try:
        base_noext = speak_with_sfx(greet)   # devuelve ruta absoluta SIN extensión
        # STREAM FILE recibe ruta sin extensión y elige el mejor formato.
        # Como ya es .ulaw 8k, lo tomará perfecto.
        agi.stream_file(base_noext)
    except Exception as e:
        agi.verbose(f"TTS failed: {e}", 1)
        agi.stream_file("beep")

    # Aquí continúa tu loop: grabar, ASR, llamar a ChatGPT, volver a speak_with_sfx(), etc.
    # ...
    agi.hangup()

if __name__ == "__main__":
    main()
