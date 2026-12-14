"""Cartão da câmera como unidade de rede (WebDAV, só leitura, só neste PC).

Estrutura mostrada no Explorer:
    /2026-12-14/
        Movimento/                     só os trechos com movimento
            00.04.32 a 00.05.11.m2ts
        00h/ 01h/ ... 23h/             tudo, por hora
            00.00.00 a 00.04.32.m2ts
            00.04.32 a 00.05.11 (movimento).m2ts

Abrir um arquivo puxa o trecho do cartão (RTSP, 2x o tempo real), converte para .m2ts (MPEG-TS)
e guarda no cache, então a segunda vez é instantânea.

Uso:    python servidor.py [--config camera.json]      (porta 8737)
Mapear: net use K: http://localhost:8737/
"""
import json, os, re, sys, time, threading, hashlib, logging
from datetime import datetime, timedelta, timezone
from email.utils import formatdate
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape

from dvrip import DVRIP
from baixar import baixar
import config

AQUI = os.path.dirname(os.path.abspath(__file__))
CACHE = os.environ.get("CARTAO_CAMERA_CACHE", os.path.join(os.environ.get("LOCALAPPDATA", AQUI), "cartao-camera", "cache"))
PORTA = int(os.environ.get("CARTAO_CAMERA_PORTA", "8737"))
FOLGA = 1.10            # tamanho anunciado = tamanho do .dav * FOLGA (o .ts é completado com pacotes nulos)
DIAS_MAX = 60           # quantos dias para trás procurar no cartão

from logging.handlers import RotatingFileHandler
_saidas = [RotatingFileHandler(os.path.join(AQUI, "servidor.log"), maxBytes=2_000_000, backupCount=2, encoding="utf-8")]
if sys.stdout:  # com pythonw (sem janela) não há tela
    _saidas.append(logging.StreamHandler(sys.stdout))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=_saidas)
log = logging.getLogger("cartao")

CFG = config.carregar()
os.makedirs(CACHE, exist_ok=True)


# ---------------------------------------------------------------- catálogo
class Catalogo:
    """Lista o que há no cartão, via mediaFileFind pela porta 37777. Guarda em memória por um tempo."""

    def __init__(self):
        self.lock = threading.Lock()
        self.dias = (0, [])          # (quando, ["2026-12-14", ...])
        self.por_dia = {}            # dia -> (quando, [clip, ...])

    def _conectar(self):
        c = DVRIP(CFG["host"], timeout=15)
        r = c.login(CFG["usuario"], CFG["senha"])
        if not r["ok"]:
            raise RuntimeError(f"login na câmera falhou (código {r['codigo']})")
        return c

    def _buscar(self, c, inicio, fim, limite=None):
        f = c.call("mediaFileFind.factory.create")
        obj = f.get("result")
        try:
            r = c.call("mediaFileFind.findFile", {"condition": {
                "Channel": 0, "StartTime": inicio, "EndTime": fim, "Types": ["dav"], "Flags": None, "Events": None}},
                object=obj)
            if not r.get("result"):
                return []
            todos = []
            while True:
                lote = min(100, limite - len(todos)) if limite else 100
                r = c.call("mediaFileFind.findNextFile", {"count": lote}, object=obj)
                infos = (r.get("params") or {}).get("infos") or []
                todos += infos
                if len(infos) < lote or (limite and len(todos) >= limite):
                    return todos
        finally:
            c.call("mediaFileFind.close", object=obj)
            c.call("mediaFileFind.destroy", object=obj)

    def listar_dias(self):
        with self.lock:
            quando, dias = self.dias
            if time.time() - quando < 300 and dias:
                return dias
            c = self._conectar()
            try:
                hoje = datetime.now()
                ini = (hoje - timedelta(days=DIAS_MAX)).strftime("%Y-%m-%d 00:00:00")
                primeiro = self._buscar(c, ini, hoje.strftime("%Y-%m-%d 23:59:59"), limite=1)
            finally:
                c.s.close()
            if not primeiro:
                dias = []
            else:
                d0 = datetime.strptime(primeiro[0]["StartTime"][:10], "%Y-%m-%d")
                dias = [(d0 + timedelta(days=i)).strftime("%Y-%m-%d") for i in range((hoje - d0).days + 1)]
            self.dias = (time.time(), dias)
            log.info("dias no cartão: %s a %s (%d)", dias[0] if dias else "-", dias[-1] if dias else "-", len(dias))
            return dias

    def listar_dia(self, dia):
        with self.lock:
            quando, clips = self.por_dia.get(dia, (0, None))
            hoje = datetime.now().strftime("%Y-%m-%d")
            validade = 60 if dia == hoje else 3600
            if clips is not None and time.time() - quando < validade:
                return clips
            c = self._conectar()
            try:
                infos = self._buscar(c, f"{dia} 00:00:00", f"{dia} 23:59:59")
            finally:
                c.s.close()
            clips = []
            for i in infos:
                if i.get("VideoStream", "Main") != "Main" or not i["StartTime"].startswith(dia):
                    continue
                ini, fim = i["StartTime"][11:].replace(":", "."), i["EndTime"][11:].replace(":", ".")
                mov = "VideoMotion" in (i.get("Events") or []) or "[M]" in i["FilePath"]
                clips.append({
                    "path": i["FilePath"], "inicio": i["StartTime"], "fim": i["EndTime"],
                    "hora": i["StartTime"][11:13], "movimento": mov,
                    "nome_hora": f"{ini} a {fim}{' (movimento)' if mov else ''}.m2ts",
                    "nome_mov": f"{ini} a {fim}.m2ts",
                    "dav": int(i.get("Length") or 0),
                })
            self.por_dia[dia] = (time.time(), clips)
            log.info("dia %s: %d trechos (%d com movimento)", dia, len(clips), sum(c["movimento"] for c in clips))
            return clips


CAT = Catalogo()


def tamanho_anunciado(clip):
    cache = arquivo_cache(clip)
    if os.path.exists(cache + ".ok") and os.path.exists(cache):
        return os.path.getsize(cache)
    n = int(clip["dav"] * FOLGA) + 188 * 64
    return n - n % 188


def arquivo_cache(clip):
    h = hashlib.sha1(clip["path"].encode()).hexdigest()[:16]
    return os.path.join(CACHE, f"{clip['inicio'][:10]}_{clip['inicio'][11:].replace(':', '')}_{h}.ts")


# ---------------------------------------------------------------- conversões
class Limitado:
    """Arquivo que para de aceitar bytes depois de 'limite' (o .ts nunca passa do anunciado)."""

    def __init__(self, f, limite):
        self.f, self.limite, self.n = f, limite, 0

    def write(self, b):
        sobra = self.limite - self.n
        if sobra <= 0:
            return
        b = b[:sobra]
        self.f.write(b)
        self.f.flush()
        self.n += len(b)


class Conversao:
    def __init__(self, clip):
        self.clip = clip
        # grava direto no nome final; o arquivo ".ok" marca que terminou. (Renomear no fim falhava no
        # Windows: não dá para renomear um arquivo que outra thread está lendo para entregar ao cliente.)
        self.final = arquivo_cache(clip)
        self.marca = self.final + ".ok"
        self.total = tamanho_anunciado(clip)
        self.pronto = threading.Event()
        self.erro = None
        threading.Thread(target=self._rodar, daemon=True).start()

    def _rodar(self):
        t0 = time.time()
        try:
            with SEM_CAMERA:
                with open(self.final, "wb") as f:
                    lim = Limitado(f, self.total)
                    n = baixar(CFG["host"], CFG["usuario"], CFG["senha"], self.clip["path"], lim)
                    if n > self.total:
                        log.warning("%s: .ts (%d) maior que o anunciado (%d); final cortado", self.clip["path"], n, self.total)
                    # completa com pacotes nulos até o tamanho anunciado
                    nulo = bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184
                    while lim.n + 188 <= self.total:
                        lim.write(nulo)
            open(self.marca, "w").close()
            log.info("convertido %s em %.0fs", os.path.basename(self.final), time.time() - t0)
        except Exception as e:
            self.erro = e
            log.exception("falha ao converter %s", self.clip["path"])
        finally:
            self.pronto.set()
            with LOCK_CONV:
                CONVERSOES.pop(self.final, None)

    def ler(self, inicio, fim):
        """Gera os bytes [inicio, fim] à medida que a conversão avança."""
        pos = inicio
        while pos <= fim:
            caminho = self.final
            if self.erro:
                raise self.erro
            try:
                disponivel = os.path.getsize(caminho)
            except FileNotFoundError:
                disponivel = 0
            if disponivel > pos:
                with open(caminho, "rb") as f:
                    f.seek(pos)
                    bloco = f.read(min(fim + 1, disponivel) - pos)
                pos += len(bloco)
                yield bloco
            elif self.pronto.is_set():
                if self.erro:
                    raise self.erro
                return
            else:
                time.sleep(0.2)


SEM_CAMERA = threading.Semaphore(2)   # no máximo 2 trechos puxados ao mesmo tempo
LOCK_CONV = threading.Lock()
CONVERSOES = {}


def conversao(clip):
    final = arquivo_cache(clip)
    with LOCK_CONV:
        if final in CONVERSOES:
            return CONVERSOES[final]
        if os.path.exists(final + ".ok") and os.path.exists(final):
            return None
        c = Conversao(clip)
        CONVERSOES[final] = c
        return c


# ---------------------------------------------------------------- caminhos
def resolver(caminho):
    """'/2026-12-14/00h/x.ts' -> ('arquivo', clip) | ('pasta', [filhos]) | None."""
    partes = [p for p in unquote(caminho).split("/") if p]
    if not partes:
        return ("pasta", [(d, None) for d in CAT.listar_dias()])
    dia = partes[0]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dia) or dia not in CAT.listar_dias():
        return None
    clips = CAT.listar_dia(dia)
    if len(partes) == 1:
        horas = sorted({c["hora"] for c in clips})
        filhos = ([("Movimento", None)] if any(c["movimento"] for c in clips) else []) + [(f"{h}h", None) for h in horas]
        return ("pasta", filhos)
    pasta = partes[1]
    if pasta == "Movimento":
        lista = [(c["nome_mov"], c) for c in clips if c["movimento"]]
    elif re.fullmatch(r"\d{2}h", pasta):
        lista = [(c["nome_hora"], c) for c in clips if c["hora"] == pasta[:2]]
    else:
        return None
    if len(partes) == 2:
        return ("pasta", lista)
    if len(partes) == 3:
        for nome, c in lista:
            if nome == partes[2]:
                return ("arquivo", c)
    return None


def _http_data(dt):
    return formatdate(dt.timestamp(), usegmt=True)


def _local(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- WebDAV
class Handler(BaseHTTPRequestHandler):
    server_version = "cartao-camera/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    def _vazio(self, code, extra=None):
        self.send_response(code)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _path(self):
        return urlsplit(self.path).path

    def do_OPTIONS(self):
        self._vazio(200, {"DAV": "1,2", "MS-Author-Via": "DAV",
                          "Allow": "OPTIONS, GET, HEAD, PROPFIND, LOCK, UNLOCK"})

    def _negar(self):
        self._vazio(403)

    do_PUT = do_DELETE = do_MKCOL = do_COPY = do_MOVE = do_PROPPATCH = do_POST = _negar

    def do_LOCK(self):
        # o Windows às vezes pede trava ao abrir; devolvemos uma trava fictícia (é tudo só leitura)
        tok = "opaquelocktoken:" + hashlib.md5(self.path.encode()).hexdigest()
        corpo = (f'<?xml version="1.0" encoding="utf-8"?><D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>'
                 f'<D:locktype><D:write/></D:locktype><D:lockscope><D:exclusive/></D:lockscope><D:depth>0</D:depth>'
                 f'<D:timeout>Second-3600</D:timeout><D:locktoken><D:href>{tok}</D:href></D:locktoken>'
                 f'</D:activelock></D:lockdiscovery></D:prop>').encode()
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        self.send_response(200)
        self.send_header("Lock-Token", f"<{tok}>")
        self.send_header("Content-Type", 'application/xml; charset="utf-8"')
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_UNLOCK(self):
        self._vazio(204)

    def _entrada(self, href, nome, clip):
        if clip is None:
            props = "<D:resourcetype><D:collection/></D:resourcetype>"
            mod = datetime.now(timezone.utc)
            cria = mod
        else:
            props = (f"<D:resourcetype/><D:getcontentlength>{tamanho_anunciado(clip)}</D:getcontentlength>"
                     f"<D:getcontenttype>video/mp2t</D:getcontenttype>"
                     f"<D:getetag>\"{hashlib.md5(clip['path'].encode()).hexdigest()}\"</D:getetag>")
            mod = _local(clip["fim"]).astimezone()
            cria = _local(clip["inicio"]).astimezone()
        return (f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>"
                f"<D:displayname>{escape(nome)}</D:displayname>{props}"
                f"<D:getlastmodified>{_http_data(mod)}</D:getlastmodified>"
                f"<D:creationdate>{cria.strftime('%Y-%m-%dT%H:%M:%SZ')}</D:creationdate>"
                f"<D:iscollection>{0 if clip else 1}</D:iscollection>"
                f"</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")

    def do_PROPFIND(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        caminho = self._path()
        try:
            r = resolver(caminho)
        except Exception as e:
            log.exception("PROPFIND %s", caminho)
            self._vazio(503)
            return
        if r is None:
            self._vazio(404)
            return
        tipo, alvo = r
        base = caminho if caminho.endswith("/") or tipo == "arquivo" else caminho + "/"
        nome_proprio = unquote(base.rstrip("/").split("/")[-1]) or "Câmera"
        partes = [self._entrada(base, nome_proprio, alvo if tipo == "arquivo" else None)]
        if tipo == "pasta" and self.headers.get("Depth", "1") != "0":
            for nome, clip in alvo:
                href = base + quote(nome) + ("" if clip else "/")
                partes.append(self._entrada(href, nome, clip))
        corpo = ('<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">'
                 + "".join(partes) + "</D:multistatus>").encode("utf-8")
        self.send_response(207)
        self.send_header("Content-Type", 'application/xml; charset="utf-8"')
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_HEAD(self):
        self._get(corpo=False)

    def do_GET(self):
        self._get(corpo=True)

    def _get(self, corpo):
        caminho = self._path()
        try:
            r = resolver(caminho)
        except Exception:
            log.exception("GET %s", caminho)
            self._vazio(503)
            return
        if r is None:
            self._vazio(404)
            return
        tipo, clip = r
        if tipo == "pasta":
            html = "<html><body><h3>Cartão da câmera</h3>" + "".join(
                f'<a href="{quote(n)}{"" if c else "/"}">{escape(n)}</a><br>' for n, c in clip) + "</body></html>"
            b = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            if corpo:
                self.wfile.write(b)
            return
        total = tamanho_anunciado(clip)
        ini, fim = 0, total - 1
        rng = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if rng and (rng.group(1) or rng.group(2)):
            if rng.group(1):
                ini = int(rng.group(1))
                fim = int(rng.group(2)) if rng.group(2) else total - 1
            else:
                ini = total - int(rng.group(2))
            fim = min(fim, total - 1)
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(fim - ini + 1))
        self.send_header("Last-Modified", _http_data(_local(clip["fim"]).astimezone()))
        if rng:
            self.send_header("Content-Range", f"bytes {ini}-{fim}/{total}")
        self.end_headers()
        if not corpo:
            return
        conv = conversao(clip)
        try:
            if conv is None:
                with open(arquivo_cache(clip), "rb") as f:
                    f.seek(ini)
                    resta = fim - ini + 1
                    while resta > 0:
                        b = f.read(min(1 << 20, resta))
                        if not b:
                            break
                        self.wfile.write(b)
                        resta -= len(b)
            else:
                log.info("convertendo %s (%s)", clip["nome_hora"], clip["path"])
                for b in conv.ler(ini, fim):
                    self.wfile.write(b)
        except (ConnectionError, BrokenPipeError):
            pass


class ServidorV6(ThreadingHTTPServer):
    address_family = __import__("socket").AF_INET6


def main():
    # escuta no IPv4 e no IPv6, só no próprio PC: o WebClient do Windows às vezes
    # resolve "localhost" para ::1 (aconteceu depois de reiniciar o serviço) e às vezes para 127.0.0.1
    srv = ThreadingHTTPServer(("127.0.0.1", PORTA), Handler)
    srv.daemon_threads = True
    try:
        srv6 = ServidorV6(("::1", PORTA), Handler)
        srv6.daemon_threads = True
        threading.Thread(target=srv6.serve_forever, daemon=True).start()
    except OSError as e:
        log.warning("IPv6 (::1) indisponível: %s", e)
    log.info("servindo o cartão em http://localhost:%d/  (cache: %s)", PORTA, CACHE)
    srv.serve_forever()


if __name__ == "__main__":
    main()
