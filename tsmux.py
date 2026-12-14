"""RTP (H.265 ou H.264 + AAC MPEG4-GENERIC) -> MPEG-TS. Só biblioteca padrão.

Recebe pacotes RTP já separados por canal (0 = vídeo, 2 = áudio, no RTSP intercalado)
e escreve um .ts que o VLC e o Windows abrem.
"""
import struct

TS = 188
PID_PMT, PID_V, PID_A = 0x1000, 0x100, 0x101


def _crc32_mpeg(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if crc & 0x80000000 else (crc << 1) & 0xFFFFFFFF
    return crc


def _section(table_id: int, body: bytes, ext_id: int) -> bytes:
    # cabeçalho longo de seção PSI: syntax=1, comprimento inclui ext_id..CRC
    length = 5 + len(body) + 4
    head = bytes([table_id, 0xB0 | (length >> 8), length & 0xFF]) + struct.pack(">H", ext_id) + bytes([0xC1, 0, 0])
    sec = head + body
    return sec + struct.pack(">I", _crc32_mpeg(sec))


class TSWriter:
    def __init__(self, out, audio=True, codec="H265"):
        self.out = out
        self.codec = codec
        self.audio = audio
        self.cc = {}
        self.written = 0
        self._psi_count = 0

    # ---------- baixo nível ----------
    def _packet(self, pid, payload, start=False, adapt=b""):
        cc = self.cc.get(pid, 0)
        self.cc[pid] = (cc + 1) & 0xF
        has_adapt = bool(adapt) or len(payload) < 184
        if has_adapt:
            fill = 184 - len(payload) - 1  # 1 byte do campo adaptation_field_length
            if adapt:
                body = adapt + b"\xff" * (fill - len(adapt))
            else:
                body = (b"\x00" + b"\xff" * (fill - 1)) if fill > 0 else b""
            af = bytes([fill]) + body
            ctrl = 0x30
        else:
            af = b""
            ctrl = 0x10
        hdr = bytes([0x47, (0x40 if start else 0) | (pid >> 8), pid & 0xFF, ctrl | cc])
        pkt = hdr + af + payload
        assert len(pkt) == TS, len(pkt)
        self.out.write(pkt)
        self.written += TS

    def _psi(self):
        pat = _section(0x00, struct.pack(">HH", 1, 0xE000 | PID_PMT), 1)
        tipo = 0x24 if self.codec == "H265" else 0x1B  # 0x24 = HEVC, 0x1B = H.264
        streams = struct.pack(">BHH", tipo, 0xE000 | PID_V, 0xF000)
        if self.audio:
            streams += struct.pack(">BHH", 0x0F, 0xE000 | PID_A, 0xF000)  # 0x0F = AAC ADTS
        pmt = _section(0x02, struct.pack(">HH", 0xE000 | PID_V, 0xF000) + streams, 1)
        for pid, sec in ((0, pat), (PID_PMT, pmt)):
            payload = b"\x00" + sec
            self._packet(pid, payload + b"\xff" * (184 - len(payload)), start=True)

    @staticmethod
    def _pts_bytes(pts, marker=0x21):
        pts &= (1 << 33) - 1
        return bytes([marker | ((pts >> 29) & 0x0E), (pts >> 22) & 0xFF, ((pts >> 14) & 0xFE) | 1,
                      (pts >> 7) & 0xFF, ((pts << 1) & 0xFE) | 1])

    def _pes(self, pid, stream_id, data, pts, pcr=None):
        hdr_data = self._pts_bytes(pts)
        pes_len = 3 + len(hdr_data) + len(data)
        pes = b"\x00\x00\x01" + bytes([stream_id]) + struct.pack(">H", pes_len if pes_len <= 0xFFFF else 0) \
            + bytes([0x80, 0x80, len(hdr_data)]) + hdr_data + data
        first = True
        while pes:
            adapt = b""
            if first and pcr is not None:
                base = pcr & ((1 << 33) - 1)
                adapt = b"\x10" + struct.pack(">IH", base >> 1, ((base & 1) << 15) | 0x7E00)
            room = 184 - ((1 + len(adapt)) if adapt else 0)
            chunk, pes = pes[:room], pes[room:]
            self._packet(pid, chunk, start=first, adapt=adapt)
            first = False

    # ---------- alto nível ----------
    def video_au(self, annexb: bytes, pts90k: int):
        if self._psi_count % 40 == 0:
            self._psi()
        self._psi_count += 1
        aud = b"\x00\x00\x00\x01\x46\x01\x50" if self.codec == "H265" else b"\x00\x00\x00\x01\x09\xf0"
        self._pes(PID_V, 0xE0, aud + annexb, pts90k + 63000, pcr=pts90k + 45000)

    def audio_frame(self, adts: bytes, pts90k: int):
        if self.audio:
            self._pes(PID_A, 0xC0, adts, pts90k + 63000)

    def pad_to(self, size):
        """Completa com pacotes nulos (PID 0x1FFF) até 'size' bytes; os players ignoram."""
        null = bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184
        while self.written + TS <= size:
            self.out.write(null)
            self.written += TS


class Depacketizer:
    """Remonta H.265 (RFC 7798) / H.264 (RFC 6184) e AAC-hbr (RFC 3640) a partir do RTP."""

    def __init__(self, ts: TSWriter, aac_config_hex="1408", audio_clock=16000):
        self.ts = ts
        self.h264 = ts.codec == "H264"
        self.nals = []
        self.fu = None
        self.cur_ts = None
        self.v_base = None
        self.a_base = None
        self.audio_clock = audio_clock
        asc = int(aac_config_hex, 16)
        self.aac_profile = (asc >> 11) - 1           # objeto AAC - 1 para o ADTS
        self.aac_freq = (asc >> 7) & 0xF
        self.aac_ch = (asc >> 3) & 0xF

    @staticmethod
    def _rtp(pkt):
        cc = pkt[0] & 0x0F
        ext = pkt[0] & 0x10
        pad = pkt[0] & 0x20
        marker = pkt[1] & 0x80
        ts = struct.unpack(">I", pkt[4:8])[0]
        off = 12 + 4 * cc
        if ext:
            off += 4 + 4 * struct.unpack(">H", pkt[off + 2:off + 4])[0]
        end = len(pkt) - (pkt[-1] if pad else 0)
        return ts, bool(marker), pkt[off:end]

    def _flush_video(self):
        if self.nals and self.cur_ts is not None:
            if self.v_base is None:
                self.v_base = self.cur_ts
            pts = (self.cur_ts - self.v_base) & 0xFFFFFFFF
            self.ts.video_au(b"".join(b"\x00\x00\x00\x01" + n for n in self.nals), pts)
        self.nals = []

    def video(self, pkt):
        ts, marker, p = self._rtp(pkt)
        if len(p) < 3:
            return
        if self.cur_ts is not None and ts != self.cur_ts:
            self._flush_video()
        self.cur_ts = ts
        if self.h264:
            self._video_h264(p)
            if marker:
                self._flush_video()
            return
        ntype = (p[0] >> 1) & 0x3F
        if ntype == 48:  # AP: vários NALs agregados
            i = 2
            while i + 2 <= len(p):
                n = struct.unpack(">H", p[i:i + 2])[0]
                self.nals.append(p[i + 2:i + 2 + n])
                i += 2 + n
        elif ntype == 49:  # FU: NAL fragmentado
            fu = p[2]
            if fu & 0x80:
                hdr = bytes([(p[0] & 0x81) | ((fu & 0x3F) << 1), p[1]])
                self.fu = bytearray(hdr + p[3:])
            elif self.fu is not None:
                self.fu += p[3:]
            if fu & 0x40 and self.fu is not None:
                self.nals.append(bytes(self.fu))
                self.fu = None
        else:
            self.nals.append(p)
        if marker:
            self._flush_video()

    def _video_h264(self, p):
        ntype = p[0] & 0x1F
        if ntype == 24:  # STAP-A
            i = 1
            while i + 2 <= len(p):
                n = struct.unpack(">H", p[i:i + 2])[0]
                self.nals.append(p[i + 2:i + 2 + n])
                i += 2 + n
        elif ntype == 28:  # FU-A
            fu = p[1]
            if fu & 0x80:
                self.fu = bytearray(bytes([(p[0] & 0xE0) | (fu & 0x1F)]) + p[2:])
            elif self.fu is not None:
                self.fu += p[2:]
            if fu & 0x40 and self.fu is not None:
                self.nals.append(bytes(self.fu))
                self.fu = None
        else:
            self.nals.append(p)

    def audio(self, pkt):
        ts, _, p = self._rtp(pkt)
        if len(p) < 4:
            return
        if self.a_base is None:
            # alinha o áudio ao relógio do vídeo pelo primeiro pacote de cada um
            self.a_base = ts
        hdr_bits = struct.unpack(">H", p[0:2])[0]
        n_au = hdr_bits // 16
        sizes = [struct.unpack(">H", p[2 + 2 * k:4 + 2 * k])[0] >> 3 for k in range(n_au)]
        off = 2 + 2 * n_au
        for k, size in enumerate(sizes):
            frame = p[off:off + size]
            off += size
            flen = len(frame) + 7
            adts = bytes([
                0xFF, 0xF1,
                ((self.aac_profile & 3) << 6) | ((self.aac_freq & 0xF) << 2) | ((self.aac_ch >> 2) & 1),
                ((self.aac_ch & 3) << 6) | ((flen >> 11) & 3),
                (flen >> 3) & 0xFF,
                ((flen & 7) << 5) | 0x1F,
                0xFC,
            ]) + frame
            pts = ((ts - self.a_base) & 0xFFFFFFFF) + k * 1024
            self.ts.audio_frame(adts, pts * 90000 // self.audio_clock)

    def finish(self):
        self._flush_video()
