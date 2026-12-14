"""Ferramenta de linha de comando: testa a câmera e mexe no cartão sem o servidor.

    python explorar.py info                       login + modelo, firmware, cartão e codec
    python explorar.py lista 2026-12-14           trechos do dia
    python explorar.py lista 2026-12-14 --mov     só os trechos com movimento
    python explorar.py baixar "<caminho do .dav>" saida.m2ts

Todas aceitam --config <camera.json>. Use 'info' primeiro: se o login passar e aparecer o cartão,
a câmera é compatível.
"""
import sys, time
import config
from dvrip import DVRIP
from baixar import baixar


def conectar(cfg):
    c = DVRIP(cfg["host"], timeout=15)
    r = c.login(cfg["usuario"], cfg["senha"])
    if not r["ok"]:
        sys.exit(f"Login recusado (código {r['codigo']}). Confira usuário e senha "
                 f"(nas Imou, a senha é a 'chave de acesso'/safety code da etiqueta).")
    return c


def info(cfg):
    c = conectar(cfg)
    print("login: ok")
    for m, campo in (("magicBox.getDeviceType", "type"), ("magicBox.getSerialNo", "sn")):
        print(f"{m.split('.')[1][3:]}: {(c.call(m).get('params') or {}).get(campo)}")
    v = (c.call("magicBox.getSoftwareVersion").get("params") or {}).get("version") or {}
    print(f"firmware: {v.get('Version')} ({v.get('BuildDate')})")
    st = c.call("storage.factory.instance").get("result")
    for d in (c.call("storage.getDeviceAllInfo", object=st).get("params") or {}).get("info", []):
        for p in d.get("Detail", []):
            print(f"cartão: {p.get('Path')}  {p.get('UsedBytes', 0)/1e9:.1f} de {p.get('TotalBytes', 0)/1e9:.1f} GB usados")
    enc = (c.call("configManager.getConfig", {"name": "Encode"}).get("params") or {}).get("table")
    ch = enc[0] if isinstance(enc, list) else (enc or {})
    for nome, chave in (("principal", "MainFormat"), ("leve", "ExtraFormat")):
        f = (ch.get(chave) or [{}])[0].get("Video", {})
        print(f"fluxo {nome}: {f.get('Compression')} {f.get('Width')}x{f.get('Height')} {f.get('FPS')} fps {f.get('BitRate')} kbps")


def lista(cfg, dia, so_mov):
    c = conectar(cfg)
    obj = c.call("mediaFileFind.factory.create").get("result")
    c.call("mediaFileFind.findFile", {"condition": {"Channel": 0, "StartTime": f"{dia} 00:00:00",
           "EndTime": f"{dia} 23:59:59", "Types": ["dav"], "Flags": None, "Events": None}}, object=obj)
    total = 0
    while True:
        infos = (c.call("mediaFileFind.findNextFile", {"count": 100}, object=obj).get("params") or {}).get("infos") or []
        for i in infos:
            mov = "VideoMotion" in (i.get("Events") or [])
            if so_mov and not mov:
                continue
            total += 1
            print(f"{i['StartTime'][11:]} a {i['EndTime'][11:]}  {int(i.get('Length', 0))/1e6:6.1f} MB"
                  f"{'  movimento' if mov else ''}  {i['FilePath']}")
        if len(infos) < 100:
            break
    c.call("mediaFileFind.close", object=obj)
    c.call("mediaFileFind.destroy", object=obj)
    print(f"{total} trechos")


def main():
    args = [a for a in sys.argv[1:]]
    if "--config" in args:
        i = args.index("--config"); del args[i:i + 2]
    if not args:
        sys.exit(__doc__)
    cfg = config.carregar()
    cmd = args[0]
    if cmd == "info":
        info(cfg)
    elif cmd == "lista" and len(args) >= 2:
        lista(cfg, args[1], "--mov" in args)
    elif cmd == "baixar" and len(args) >= 3:
        t0 = time.time()
        with open(args[2], "wb") as f:
            n = baixar(cfg["host"], cfg["usuario"], cfg["senha"], args[1], f)
        print(f"{n/1e6:.2f} MB em {time.time()-t0:.0f}s -> {args[2]}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
