"""Puxa um arquivo do cartão da câmera pelo RTSP e grava como MPEG-TS."""
import re
from rtsp import RTSP, file_uri
from tsmux import TSWriter, Depacketizer

def baixar(host, user, pw, path, out, speed="2.0", pad_to=None, progress=None):
    """Grava em 'out' (qualquer objeto com .write) o arquivo 'path' do cartão.

    speed="2.0" é o máximo testado em que a câmera ainda manda todos os quadros;
    acima disso ela passa a pular quadros (manda só parte do vídeo).
    """
    c = RTSP(host, user, pw)
    tracks, sdp, _ = c.open(file_uri(host, path), {"Speed": speed})
    cfg = re.search(r"config=([0-9A-Fa-f]+)", sdp)
    clock = re.search(r"MPEG4-GENERIC/(\d+)", sdp)
    has_audio = any(t["kind"] == "audio" for t in tracks)
    vid = next((t["codec"] for t in tracks if t["kind"] == "video"), "H265/90000")
    codec = "H264" if vid.upper().startswith("H264") else "H265"
    ts = TSWriter(out, audio=has_audio, codec=codec)
    dp = Depacketizer(ts, cfg.group(1) if cfg else "1408", int(clock.group(1)) if clock else 16000)
    for ch, p in c.packets(idle_timeout=5):
        if ch == 0: dp.video(p)
        elif ch == 2 and has_audio: dp.audio(p)
        if progress: progress(ts.written)
    dp.finish()
    try: c.s.close()
    except Exception: pass
    if pad_to: ts.pad_to(pad_to)
    return ts.written
