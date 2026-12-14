"""Cliente mínimo do protocolo DVRIP (Dahua) pela porta 37777. Só biblioteca padrão."""
import socket, struct, json, hashlib

def _gen1(password):
    d = hashlib.md5(password.encode("latin-1")).digest()
    out = []
    for i in range(0, 16, 2):
        v = (d[i] + d[i + 1]) % 62
        out.append(chr(v + 48 if v < 10 else v + 55 if v < 36 else v + 61))
    return "".join(out)

class DVRIP:
    def __init__(self, host, port=37777, timeout=15):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.session = 0
        self.id = 0

    def _exact(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise ConnectionError("conexão fechada pela câmera")
            b += c
        return b

    def recv(self):
        hdr = self._exact(32)
        n = struct.unpack("<I", hdr[4:8])[0]
        return hdr, self._exact(n) if n else b""

    def login(self, user, password):
        # 1) pedido de realm/random
        self.s.sendall(struct.pack(">I", 0xa0010000) + b"\x00" * 20 + struct.pack(">Q", 0x050201010000a1aa))
        hdr, data = self.recv()
        txt = data.decode("latin-1")
        realm = txt[txt.find("Login to"):txt.find("\r\n")]
        rnd = txt[txt.rfind(":") + 1:].strip()
        ha1 = hashlib.md5(f"{user}:{realm}:{password}".encode()).hexdigest().upper()
        gen2 = hashlib.md5(f"{user}:{rnd}:{ha1}".encode()).hexdigest().upper()
        old = hashlib.md5(f"{user}:{rnd}:{_gen1(password)}".encode()).hexdigest().upper()
        h = f"{user}&&{gen2}{old}".encode()
        # 2) envio do hash
        self.s.sendall(struct.pack(">I", 0xa0050000) + struct.pack("<I", len(h)) + b"\x00" * 16
                       + struct.pack(">Q", 0x050200080000a1aa) + h)
        hdr2, data2 = self.recv()
        err = hdr2[8:10]
        self.session = struct.unpack("<I", hdr2[16:20])[0]
        return {"desafio": txt.strip(), "codigo": err.hex(), "sessao": self.session,
                "ok": err == b"\x00\x08", "extra": data2[:300].decode("latin-1", "replace")}

    def call(self, method, params=None, **extra):
        """Chamada JSON-RPC por dentro do DVRIP (cabeçalho f6)."""
        self.id += 1
        body = json.dumps({"method": method, "params": params, "id": self.id, "session": self.session, **extra}).encode()
        hdr = (struct.pack(">I", 0xf6000000) + struct.pack("<II", len(body), self.id) + b"\x00" * 4
               + struct.pack("<I", len(body)) + b"\x00" * 4 + struct.pack("<I", self.session) + b"\x00" * 4)
        self.s.sendall(hdr + body)
        while True:
            h, d = self.recv()
            if h[0] != 0xf6:
                continue
            try:
                msg = json.loads(d.rstrip(b"\x00").decode("utf-8", "replace"))
            except Exception:
                return {"_binario": len(d)}
            if msg.get("id") == self.id:
                return msg
