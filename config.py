"""Onde achar o camera.json (host, usuário e senha da câmera).

Ordem de busca:
  1. --config <caminho> na linha de comando
  2. variável de ambiente CARTAO_CAMERA_CONFIG
  3. camera.json na mesma pasta dos scripts
"""
import json, os, sys

AQUI = os.path.dirname(os.path.abspath(__file__))


def caminho_config(argv=None):
    argv = sys.argv if argv is None else argv
    if "--config" in argv:
        i = argv.index("--config")
        if i + 1 < len(argv):
            return argv[i + 1]
    return os.environ.get("CARTAO_CAMERA_CONFIG") or os.path.join(AQUI, "camera.json")


def carregar(argv=None):
    caminho = caminho_config(argv)
    if not os.path.exists(caminho):
        sys.exit(f"Configuração não encontrada: {caminho}\n"
                 f"Copie camera.exemplo.json para camera.json e preencha host, usuário e senha.")
    with open(caminho, encoding="utf-8") as f:
        cfg = json.load(f)
    for k in ("host", "usuario", "senha"):
        if not cfg.get(k):
            sys.exit(f"Falta '{k}' em {caminho}")
    return cfg
