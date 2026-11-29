"""Recarga a quente do catálogo (`make reload`), sem reiniciar o runtime.

1. Manda SIGHUP ao Tool Runtime (`docker compose kill -s HUP domain-adapters`).
2. Espera o /healthz do runtime registrar a recarga e mostra o resultado. Recusada:
   lista os problemas e sai com 1; o catálogo anterior continua valendo.
3. Aplicada: regenera gateway/. Se a config do gateway mudou (servidor novo, um
   domínio novo ou a primeira escrita de um domínio), reinicia o gateway; uma tool
   nova num servidor existente não muda a config.
4. Sincroniza as permissões das keys com o plano (POST /key/update, a key não muda).

Uso: python -m scripts.recarregar
"""

from __future__ import annotations

import json
import subprocess
import sys
import time

from catalog_tools.generate_gateway_config import CatalogoInvalido, compilar, renderizar
from scripts._comum import RAIZ, carregar_env
from scripts.bootstrap_keys import sincronizar

LER_SAUDE = (
    "import urllib.request,sys;"
    "sys.stdout.write(urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=5).read().decode())"
)


def _compose(*args: str, capturar: bool = False) -> str:
    resultado = subprocess.run(["docker", "compose", *args], cwd=RAIZ, check=True, text=True,
                               capture_output=capturar)
    return resultado.stdout if capturar else ""


def saude_do_runtime() -> dict:
    return json.loads(_compose("exec", "-T", "domain-adapters", "python", "-c", LER_SAUDE, capturar=True))


def main() -> int:
    carregar_env()
    antes = saude_do_runtime()["ultima_recarga"]["em"]
    _compose("kill", "-s", "HUP", "domain-adapters")
    for _ in range(60):
        saude = saude_do_runtime()
        if saude["ultima_recarga"]["em"] > antes:
            break
        time.sleep(0.25)
    else:
        print("ERRO: o runtime não registrou a recarga em 15 s; veja `docker compose logs domain-adapters`")
        return 1
    recarga = saude["ultima_recarga"]
    if recarga["resultado"] != "aplicada":
        print(f"RECARGA RECUSADA: o runtime segue com o catálogo {recarga['versao']}. Problemas:")
        for problema in recarga.get("problemas", []):
            print(f"  - {problema}")
        return 1
    print(f"runtime: catálogo {recarga['versao']} aplicado")
    for servidor, tools in saude["servidores"].items():
        print(f"  /{servidor}/mcp: {', '.join(tools)}")

    try:
        arquivos = renderizar(*compilar(RAIZ / "catalog"))
    except CatalogoInvalido as exc:  # o runtime aceitou, mas o plano de consumidores não
        print(f"ERRO no gerador: {exc}")
        return 1
    mudou_config = False
    for nome, conteudo in arquivos.items():
        destino = RAIZ / "gateway" / nome
        if destino.read_text(encoding="utf-8") != conteudo:
            destino.write_text(conteudo, encoding="utf-8")
            mudou_config |= nome == "config.yaml"
            print(f"gerado: gateway/{nome}")
    if mudou_config:
        print("config do gateway mudou (servidor novo): reiniciando o gateway")
        _compose("restart", "mcp-gateway")
        _compose("up", "-d", "--wait")
    else:
        print("config do gateway igual: o gateway não reinicia")
    return sincronizar()


if __name__ == "__main__":
    sys.exit(main())
