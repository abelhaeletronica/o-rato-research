"""Caçar um Markdown como nova fonte, aguardando revisão humana."""
from __future__ import annotations

import argparse
import os
from datetime import datetime
from pathlib import Path

from config_rato import REPO_ROOT, TEXTOS_ENTRADA_PADRAO, TEXTOS_POR_LIMPAR_PADRAO
from documentos_rato import extrair_frontmatter, renderizar_frontmatter, titulo_documento_indexado
from identidade_documental.contrato import impressao, normalizar_caminho, sha256_bytes, sha256_texto
from identidade_documental.operacao import caminho_registro
from identidade_documental.producao import metadados_origem
from identidade_documental.registro import Registro, bloqueio
from identidade_documental.resolver import Observacao, _registar
from i18n_rato import t


def importar(entrada: Path, raiz: Path = REPO_ROOT) -> Path:
    raiz = raiz.resolve()
    entrada = entrada.expanduser()
    if (entrada.is_symlink() or not entrada.is_file() or entrada.name.startswith(".")
            or entrada.suffix.lower() not in (".md", ".markdown")):
        raise ValueError("Selecione um arquivo Markdown regular (.md ou .markdown).")
    entrada = entrada.resolve()
    pasta = raiz / TEXTOS_POR_LIMPAR_PADRAO
    limpos = raiz / TEXTOS_ENTRADA_PADRAO
    if pasta.is_symlink() or limpos.is_symlink():
        raise ValueError("As pastas de preparação e aprovação não podem ser links simbólicos.")
    if entrada.parent in (pasta, limpos):
        raise ValueError("Este arquivo já está em preparação ou na pasta de fontes.")
    bruto = entrada.read_bytes()
    texto = bruto.decode("utf-8-sig")
    anterior, corpo = extrair_frontmatter(texto, strip_corpo=False)
    if corpo == texto and texto.partition("\n")[0].strip() == "---":
        raise ValueError("Confira a abertura, o YAML e o fechamento do frontmatter.")
    if not corpo.strip() or "\x00" in corpo:
        raise ValueError("Corpo Markdown vazio ou inválido.")

    # A autoria bibliográfica de uma ficha costuma identificar a obra comentada.
    produto = (entrada.is_relative_to(raiz / "fichas")
               or entrada.stem.upper().startswith(("FICHA_", "LEITURA_"))
               or anterior.get("papel") in ("ficha", "leitura")
               or "deriva_de_documento_id" in anterior or "geracao-corpo-sha256" in anterior)
    nome = ("fonte-" if produto else "") + entrada.stem + ".md"
    destino = pasta / nome
    rel = normalizar_caminho(destino.relative_to(raiz).as_posix())
    meta = {}
    if not produto:
        campos = ("author", "authors", "year", "doi", "url", "journal", "instituicao",
                  "lingua", "tipo", "tags", "palavras-chave")
        meta.update((k, anterior[k]) for k in campos if k in anterior)
    meta["title"] = titulo_documento_indexado(corpo, entrada, {} if produto else anterior)
    meta["papel"] = "fonte_textual"
    meta["metadados-revisao"] = True
    meta = metadados_origem(meta, entrada, sha256_bytes(bruto), novo=True)
    registro = caminho_registro(raiz)
    if not registro.is_file():
        raise RuntimeError("Registro de identidades P6 ausente. Importação cancelada.")
    with bloqueio(registro):
        reg = Registro.carregar(registro)
        if (destino.exists() or destino.is_symlink() or (limpos / nome).exists()
                or (limpos / nome).is_symlink() or reg.por_localizacao(rel)
                or reg.por_localizacao((TEXTOS_ENTRADA_PADRAO / nome).as_posix())):
            raise FileExistsError(f"Nome já ocupado: {nome}. Escolha outro nome para a cópia de entrada.")
        if entrada.is_relative_to(raiz):
            origem = reg.por_localizacao(entrada.relative_to(raiz).as_posix())
            if (len(origem) == 1 and origem[0]["estados"]
                    and origem[0]["estados"][-1].get("sha256_bytes") == meta["fonte-original"]["sha256"]):
                meta["fonte-original"]["doc_uid"] = origem[0]["doc_uid"]
        dados = f"---\n{renderizar_frontmatter(meta)}\n---\n{corpo}".encode("utf-8")
        obs = Observacao(rel, sha256_bytes(dados), sha256_texto(corpo.strip()),
                         impressao(corpo.strip()), uid=meta["doc_uid"], meta=meta)
        _registar(reg, obs, datetime.now().isoformat(timespec="seconds"), {"eventos": []},
                  uid=obs.uid, motivo="importacao_markdown")
        if entrada.read_bytes() != bruto:
            raise ValueError("Markdown alterado durante a importação.")
        pasta.mkdir(exist_ok=True)
        arquivo = destino.open("xb")
        criado = os.fstat(arquivo.fileno())
        try:
            with arquivo:
                arquivo.write(dados)
                arquivo.flush()
                os.fsync(arquivo.fileno())
            reg.gravar(registro)
        except Exception:
            # O registro pode ter sido substituído antes de falhar o fsync.
            if (not Registro.carregar(registro).get(obs.uid) and destino.exists()
                    and os.path.samestat(criado, destino.lstat())
                    and dados.startswith(destino.read_bytes())):
                destino.unlink()
            raise
    return destino


def main() -> int:
    parser = argparse.ArgumentParser(description=t("toca.cacar.op6"))
    parser.add_argument("entrada", type=Path)
    args = parser.parse_args()
    try:
        destino = importar(args.entrada)
    except (OSError, ValueError, RuntimeError) as erro:
        parser.error(str(erro))
    print(t("toca.cacar.md_revisar", caminho=destino))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
