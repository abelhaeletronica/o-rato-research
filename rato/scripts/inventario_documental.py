#!/usr/bin/env python3
"""Exporta um inventário documental independente a partir de uma leitura bruta do Roer."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import os
import tempfile
from pathlib import Path
from typing import Iterator

from contratos_roer import ROTULOS_LEITURA

SECOES_LEITURA_BRUTA = (*ROTULOS_LEITURA, "PALAVRAS-CHAVE")


def construir_inventario(leitura_path: Path) -> dict:
    from roer import extrair_frontmatter, extrair_secoes_obrigatorias, validar_leitura_parcial

    original = leitura_path.read_bytes()
    meta, corpo = extrair_frontmatter(original.decode("utf-8"))
    if meta.get("tipo") != "leitura-bruta":
        raise ValueError("Informe um Markdown de leitura bruta do Roer.")
    blocos = re.split(r"\n---\n\n## Parte (\d+)\n\n", "\n" + corpo)
    numeros = [int(n) for n in blocos[1::2]]
    if not numeros or numeros != list(range(1, len(numeros) + 1)):
        raise ValueError("As partes devem estar presentes uma única vez e em ordem.")
    if meta.get("chunks-processados") != len(numeros):
        raise ValueError("O número de partes diverge dos metadados da leitura.")

    registros = []
    for parte, leitura in zip(numeros, blocos[2::2]):
        validar_leitura_parcial(leitura, parte)
        campos = extrair_secoes_obrigatorias(
            leitura, ["LEITURA-BRUTA", *SECOES_LEITURA_BRUTA],
            permitir_cabecalhos_markdown=True, preservar_conteudo=True,
        )
        registros.append({
            "parte": parte,
            "leitura_sha256": hashlib.sha256(leitura.strip().encode("utf-8")).hexdigest(),
            "campos": {categoria: campos[categoria] for categoria in SECOES_LEITURA_BRUTA},
        })

    return {
        "versao": 1,
        "proveniencia": {
            "arquivo_leitura": str(leitura_path),
            "arquivo_leitura_sha256": hashlib.sha256(original).hexdigest(),
            "arquivo_fonte": meta.get("arquivo-original"),
            "arquivo_fonte_sha256": meta.get("fonte-sha256"),
            "provedor_leitura": meta.get("provedor-leitura"),
            "modelo_leitura": meta.get("modelo-leitura"),
        },
        "partes": registros,
    }


def construir_inventario_estruturado(leitura_path, fonte, registros):
    from contratos_roer import campos_leitura, render_leitura
    from registros_roer import digest

    original = leitura_path.read_bytes()
    partes = []
    for parte, registro in enumerate(registros, 1):
        identidade = registro["identidade"]
        if identidade["partes_fornecidas"] != [parte]:
            raise ValueError("Ordem ou escopo das leituras estruturadas divergente")
        objeto = registro["resultado"]["objeto"]
        partes.append({"parte": parte, "registro_canonico_sha256": registro["sha256"],
                       "leitura_sha256": digest(render_leitura(objeto, parte).strip()),
                       "campos": campos_leitura(objeto)})
    if not partes:
        raise ValueError("Inventário estruturado sem leituras")
    primeira = registros[0]["identidade"]
    return {"versao": 1, "partes": partes, "proveniencia": {
        "arquivo_leitura": str(leitura_path),
        "arquivo_leitura_sha256": hashlib.sha256(original).hexdigest(),
        "arquivo_fonte": fonte.name, "arquivo_fonte_sha256": primeira["fonte"]["sha256"],
        "provedor_leitura": primeira["inferência"]["provedor"],
        "modelo_leitura": primeira["inferência"]["modelo"],
    }}


def preservar_inventario(leitura_path: Path, fonte: Path, pasta: Path, *, registros=None) -> Path:
    """Publica atomicamente ou reaproveita um inventário íntegro da mesma fonte."""
    inventario = (construir_inventario(leitura_path) if registros is None
                  else construir_inventario_estruturado(leitura_path, fonte, registros))
    fonte_real = fonte.resolve(strict=True)
    proveniencia = inventario["proveniencia"]
    if (proveniencia["arquivo_fonte"] != fonte.name
            or proveniencia["arquivo_fonte_sha256"] != hashlib.sha256(fonte.read_bytes()).hexdigest()):
        raise ValueError("A proveniência da leitura bruta não coincide com a fonte atual.")
    proveniencia["caminho_fonte"] = str(fonte_real)
    identidade = hashlib.sha256(os.fsencode(fonte_real)).hexdigest()
    destino = pasta / f"{identidade}.json"
    try:
        if json.loads(destino.read_text(encoding="utf-8")) == inventario:
            return destino
    except (OSError, ValueError):
        pass

    pasta.mkdir(parents=True, exist_ok=True)
    temporario = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=pasta, prefix=".inventario-", delete=False,
        ) as arquivo:
            temporario = Path(arquivo.name)
            json.dump(inventario, arquivo, ensure_ascii=False, indent=2)
            arquivo.write("\n")
            arquivo.flush()
            os.fsync(arquivo.fileno())
        temporario.replace(destino)
    finally:
        if temporario is not None:
            temporario.unlink(missing_ok=True)
    return destino


def consultar_inventario(
    inventario: dict, *, parte: int | None = None, categoria: str | None = None,
) -> Iterator[dict]:
    """Filtra registros por parte e/ou categoria, em ordem documental."""
    if inventario.get("versao") != 1:
        raise ValueError("Versão de inventário desconhecida.")
    if categoria is not None and categoria not in SECOES_LEITURA_BRUTA:
        raise ValueError(f"Categoria desconhecida: {categoria}")
    for registro in inventario["partes"]:
        if parte is not None and registro["parte"] != parte:
            continue
        for campo, conteudo in registro["campos"].items():
            if categoria is None or categoria == campo:
                yield {
                    "parte": registro["parte"],
                    "categoria": campo,
                    "conteudo": conteudo,
                    "leitura_sha256": registro["leitura_sha256"],
                }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("leitura", type=Path, help="Markdown LEITURA_*.md")
    parser.add_argument("saida", type=Path, help="Novo arquivo JSON a criar")
    args = parser.parse_args()
    from roer import FalhaGeracao
    try:
        inventario = construir_inventario(args.leitura)
        texto = json.dumps(inventario, ensure_ascii=False, indent=2) + "\n"
        with args.saida.open("x", encoding="utf-8") as arquivo:
            arquivo.write(texto)
    except (OSError, ValueError, FalhaGeracao) as erro:
        parser.exit(1, f"Inventário não exportado: {erro}\n")


if __name__ == "__main__":
    main()
