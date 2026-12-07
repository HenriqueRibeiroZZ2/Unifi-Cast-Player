"""Servidor de teste: painel de upload + player para o UniFi Cast.

Só usa a biblioteca padrão do Python (+ ffmpeg para converter vídeos).
    python3 server.py
Painel:  http://<ip>:8080/admin/
Player:  http://<ip>:8080/player/   (essa URL vai no Web Mode do Cast)
"""
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
MEDIA_DIR = os.path.join(ROOT, "player", "media")
PLAYLIST = os.path.join(ROOT, "player", "playlist.json")
PORT = int(os.environ.get("PORT", "8080"))
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXT = {".mp4"}
# Formatos que o navegador do Cast pode não tocar: convertidos para MP4 (H.264/AAC).
CONVERT_EXT = {".mkv", ".mov", ".webm", ".avi", ".m4v"}
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def read_playlist():
    try:
        with open(PLAYLIST) as f:
            return json.load(f)
    except Exception:
        return {"items": []}


def write_playlist(data):
    with open(PLAYLIST, "w") as f:
        json.dump(data, f, indent=2)


def has_encoder(name):
    if not FFMPEG:
        return False
    out = subprocess.run([FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return f" {name} " in out


# Codificador de vídeo por hardware do Mac (muito mais rápido que o libx264).
HW_H264 = has_encoder("h264_videotoolbox")
PLAYLIST_LOCK = threading.Lock()
JOBS = {}  # id -> {name, status, progress, note, error}


def probe(path):
    """Retorna (codec_video, pix_fmt, altura, codec_audio, duração_s) usando ffprobe."""
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,pix_fmt,height:format=duration", "-of", "json", path],
        capture_output=True, text=True,
    )
    info = json.loads(out.stdout or "{}")
    streams = info.get("streams", [])
    vs = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s["codec_name"] for s in streams if s.get("codec_type") == "audio"), None)
    try:
        dur = float(info.get("format", {}).get("duration") or 0)
    except ValueError:
        dur = 0
    return vs.get("codec_name"), vs.get("pix_fmt"), vs.get("height") or 0, a, dur


def build_ffmpeg(src, dst):
    """Monta o comando mais barato possível para virar MP4 que o navegador toca."""
    v, pix, height, a, dur = probe(src)
    if v is None:
        raise ValueError("arquivo sem faixa de vídeo")

    args = [FFMPEG, "-y", "-v", "error", "-progress", "pipe:1", "-nostats",
            "-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]

    # Vídeo: H.264 8-bit já toca no navegador -> só copia (segundos).
    if v == "h264" and pix in (None, "yuv420p", "yuvj420p"):
        args += ["-c:v", "copy"]
        how = "vídeo copiado sem reconverter"
    else:
        # HEVC/10-bit/VP9 etc.: reconverte. Limita a 1080p (o player não precisa de 4K
        # e converter 4K demora muito).
        if height > 1080:
            args += ["-vf", "scale=-2:1080"]
        if HW_H264:
            args += ["-c:v", "h264_videotoolbox", "-b:v", "8M", "-pix_fmt", "yuv420p"]
            enc = "hardware do Mac"
        else:
            args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"]
            enc = "libx264"
        how = f"vídeo {v} reconvertido para H.264 {'1080p ' if height > 1080 else ''}({enc})"

    # Áudio: AAC copia; qualquer outro (AC3, E-AC3, DTS...) vira AAC estéreo (rápido).
    if a is None:
        pass
    elif a == "aac":
        args += ["-c:a", "copy"]
    else:
        args += ["-c:a", "aac", "-ac", "2", "-b:a", "160k"]
        how += f"; áudio {a} -> aac"

    return args + ["-movflags", "+faststart", dst], how, dur


def convert_job(job_id, raw_path, final_path, item, mode):
    job = JOBS[job_id]
    try:
        args, how, dur = build_ffmpeg(raw_path, final_path)
        job["note"] = how
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for line in proc.stdout:  # -progress escreve out_time_us=... periodicamente
            if line.startswith("out_time_us=") and dur > 0:
                try:
                    job["progress"] = min(99, int(int(line.split("=")[1]) / 1e6 / dur * 100))
                except ValueError:
                    pass
        err = proc.stderr.read()
        if proc.wait() != 0:
            raise RuntimeError(err.strip()[-500:] or "ffmpeg falhou")
        os.remove(raw_path)
        add_to_playlist(item, mode)
        job.update(status="pronto", progress=100)
    except Exception as e:
        for p in (raw_path, final_path):
            if os.path.exists(p):
                os.remove(p)
        job.update(status="erro", error=str(e))


def add_to_playlist(item, mode):
    with PLAYLIST_LOCK:
        pl = read_playlist()
        if mode == "replace":
            pl["items"] = [item]
        else:
            pl.setdefault("items", []).append(item)
        write_playlist(pl)
        return pl


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _json(self, status, body):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path.startswith("/api/jobs"):
            return self._json(200, {"jobs": list(JOBS.values())})
        if self.path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/admin/")
            self.end_headers()
            return
        super().do_GET()

    def do_POST(self):
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))

        if url.path == "/api/upload":
            # Corpo = bytes do arquivo. Metadados vão na query string.
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            name = os.path.basename(q.get("name", "arquivo"))
            ext = os.path.splitext(name)[1].lower()
            if ext not in IMAGE_EXT | VIDEO_EXT | CONVERT_EXT:
                self.rfile.read(length)
                return self._json(400, {"error": f"Tipo não suportado: {ext}"})
            if ext in CONVERT_EXT and not (FFMPEG and FFPROBE):
                self.rfile.read(length)
                return self._json(400, {"error": "ffmpeg não instalado; envie MP4"})

            safe = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.splitext(name)[0])[:40]
            stem = f"{int(time.time())}_{safe}"
            raw_path = os.path.join(MEDIA_DIR, stem + ext)
            with open(raw_path, "wb") as f:  # grava em blocos, sem carregar tudo na memória
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(1 << 20, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)

            final_name = stem + (".mp4" if ext in CONVERT_EXT else ext)
            item = {
                "type": "image" if ext in IMAGE_EXT else "video",
                "url": f"media/{final_name}",
                "duration": int(q.get("duration") or 10),
            }
            mode = q.get("mode", "append")

            if ext in CONVERT_EXT:
                # Converte em segundo plano: a resposta volta na hora e o vídeo entra
                # na playlist quando a conversão terminar.
                job_id = stem
                JOBS[job_id] = {"id": job_id, "name": name, "status": "convertendo", "progress": 0,
                                "note": None, "error": None}
                threading.Thread(
                    target=convert_job,
                    args=(job_id, raw_path, os.path.join(MEDIA_DIR, final_name), item, mode),
                    daemon=True,
                ).start()
                return self._json(202, {"ok": True, "job": JOBS[job_id]})

            pl = add_to_playlist(item, mode)
            return self._json(200, {"ok": True, "item": item, "playlist": pl})

        self.rfile.read(length)
        if url.path == "/api/clear":
            with PLAYLIST_LOCK:
                write_playlist({"items": []})
            return self._json(200, {"ok": True})

        self._json(404, {"error": "não encontrado"})


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def resume_pending():
    """Ao iniciar, retoma a conversão de vídeos que ficaram sem MP4 (ex.: servidor reiniciado)."""
    for fname in sorted(os.listdir(MEDIA_DIR)):
        stem, ext = os.path.splitext(fname)
        if ext.lower() not in CONVERT_EXT:
            continue
        final_path = os.path.join(MEDIA_DIR, stem + ".mp4")
        if os.path.exists(final_path):
            os.remove(final_path)  # MP4 incompleto de uma conversão interrompida
        JOBS[stem] = {"id": stem, "name": fname, "status": "convertendo", "progress": 0,
                      "note": None, "error": None}
        item = {"type": "video", "url": f"media/{stem}.mp4", "duration": 10}
        threading.Thread(target=convert_job,
                         args=(stem, os.path.join(MEDIA_DIR, fname), final_path, item, "append"),
                         daemon=True).start()
        print(f"Retomando conversão: {fname}")


if __name__ == "__main__":
    os.makedirs(MEDIA_DIR, exist_ok=True)
    if FFMPEG and FFPROBE:
        resume_pending()
    ip = lan_ip()
    print(f"Painel: http://{ip}:{PORT}/admin/")
    print(f"Player (URL para o Web Mode do Cast): http://{ip}:{PORT}/player/")
    if not FFMPEG:
        print("Aviso: ffmpeg não encontrado; MKV/MOV/WEBM não serão aceitos.")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
