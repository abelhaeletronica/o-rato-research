"""Synthetic offline support shared by the public examples."""
from pathlib import Path
import sys
import socket
import contextlib
import json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rato/scripts"))
import arrumar
import importar_markdown
import roer
from arrumar_vetorial import planejar_flexivel, substituir_documental


def block_network(*a, **k):
    raise RuntimeError("Network disabled in synthetic examples")


def library(workdir, source):
    socket.socket.connect = block_network
    workdir = workdir.resolve()
    arrumar.iniciar_biblioteca(workdir, workdir / "rato/biblioteca_referencias.sqlite")
    paths = []
    for incoming in sorted(source.glob("*.md")):
        prepared = importar_markdown.importar(incoming, workdir)
        approved = workdir / "textos-limpos" / prepared.name
        prepared.rename(approved)
        paths.append(approved)
    arrumar.texto(workdir, workdir / "rato/biblioteca_referencias.sqlite")
    return paths


def simulated_reading(*a, **k):
    obj = dict(natureza_do_trecho="textual",
               movimento="Describes a synthetic example of collective work and material memory.",
               conceitos_estruturantes=["material memory", "collective work"],
               zonas_densas=["The example connects tools, repair and shared practices."],
               referencias=["Original synthetic fixture"], palavras_chave=["repair", "memory"])
    return json.dumps(obj), {"done": True, "done_reason": "stop"}


def read(source, workdir):
    return roer.processar_documento(
        source, workdir / "fichas/fichas-finais", workdir / "fichas/leituras-brutas",
        modelo="qwen3.5:9b", sqlite_busca_path=workdir/"rato/biblioteca_referencias.sqlite",
        indexar_sqlite=False, modo="leitura", chunk_palavras=55, chunk_sobreposicao=5,
        formato_saida="json")
