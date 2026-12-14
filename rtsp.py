"""Cliente RTSP mínimo (TCP intercalado, Digest), focado em puxar gravações do cartão."""
import socket, hashlib, re, time, struct


class RTSP:
    def __init__(self, host, user, pw, port=554, timeout=15):
        self.host, self.user, self.pw = host, user, pw
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.cseq = 0; self.session = None; self.auth = None; self.buf = b""

    def _digest(self, method, uri):
        realm, nonce = self.auth
        ha1 = hashlib.md5(f"{self.user}:{realm}:{self.pw}".encode()).hexdigest()
        ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
        resp = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        return f'Digest username="{self.user}", realm="{realm}", nonce="{nonce}", uri="{uri}", response="{resp}"'

    def _read_response(self):
        while b"\r\n\r\n" not in self.buf:
            # pula pacotes intercalados que cheguem antes da resposta
            if self.buf[:1] == b"$" and len(self.buf) >= 4:
                n = struct.unpack(">H", self.buf[2:4])[0]
                if len(self.buf) >= 4 + n: self.buf = self.buf[4 + n:]; continue
            c = self.s.recv(65536)
            if not c: raise ConnectionError("fechado")
            self.buf += c
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        code = int(lines[0].split()[1])
        hdrs = {}
        for l in lines[1:]:
            k, _, v = l.partition(":"); hdrs[k.strip().lower()] = v.strip()
        n = int(hdrs.get("content-length", 0))
        while len(self.buf) < n: self.buf += self.s.recv(65536)
        body, self.buf = self.buf[:n], self.buf[n:]
        return code, hdrs, body.decode("latin-1")

    def req(self, method, uri, extra=None):
        for _ in range(2):
            self.cseq += 1
            h = {"CSeq": self.cseq, "User-Agent": "cartao-cam/0.1"}
            if self.auth: h["Authorization"] = self._digest(method, uri)
            if self.session: h["Session"] = self.session
            h.update(extra or {})
            self.s.sendall((f"{method} {uri} RTSP/1.0\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n").encode())
            code, hdrs, body = self._read_response()
            if code == 401 and not self.auth:
                w = hdrs.get("www-authenticate", "")
                self.auth = (re.search(r'realm="([^"]+)"', w).group(1), re.search(r'nonce="([^"]+)"', w).group(1))
                continue
            return code, hdrs, body

    def open(self, uri, play_headers=None):
        code, h, sdp = self.req("DESCRIBE", uri, {"Accept": "application/sdp", **(play_headers or {})})
        if code != 200: raise RuntimeError(f"DESCRIBE {code}")
        base = h.get("content-base", uri if uri.endswith("/") else uri + "/")
        tracks = []
        for media in sdp.split("m=")[1:]:
            kind = media.split()[0]
            ctl = re.search(r"a=control:(\S+)", media).group(1)
            rtpmap = (re.search(r"a=rtpmap:\d+ (\S+)", media) or [None, "?"])[1]
            fmtp = (re.search(r"a=fmtp:\d+ (.+)", media) or [None, ""])[1]
            tracks.append({"kind": kind, "ctl": ctl if ctl.startswith("rtsp") else base + ctl, "codec": rtpmap, "fmtp": fmtp})
        for i, t in enumerate(tracks):
            code, h, _ = self.req("SETUP", t["ctl"], {"Transport": f"RTP/AVP/TCP;unicast;interleaved={2*i}-{2*i+1}", **(play_headers or {})})
            if code != 200: raise RuntimeError(f"SETUP {code}")
            self.session = h["session"].split(";")[0]
        code, h, _ = self.req("PLAY", base, {"Range": "npt=0.000-", **(play_headers or {})})
        if code != 200: raise RuntimeError(f"PLAY {code} {h}")
        return tracks, sdp, h

    def packets(self, idle_timeout=5):
        """Gera (canal, payload RTP) até a câmera parar de mandar."""
        self.s.settimeout(idle_timeout)
        while True:
            while len(self.buf) < 4 or (self.buf[:1] == b"$" and len(self.buf) < 4 + struct.unpack(">H", self.buf[2:4])[0]):
                try: c = self.s.recv(262144)
                except socket.timeout: return
                if not c: return
                self.buf += c
            if self.buf[:1] != b"$":
                # mensagem RTSP no meio do fluxo (ex.: ANNOUNCE de fim); descarta o cabeçalho
                i = self.buf.find(b"$")
                if i < 0: self.buf = b""; continue
                self.buf = self.buf[i:]; continue
            ch = self.buf[1]; n = struct.unpack(">H", self.buf[2:4])[0]
            pkt, self.buf = self.buf[4:4 + n], self.buf[4 + n:]
            yield ch, pkt

def file_uri(host, path):
    return f"rtsp://{host}:554" + path
