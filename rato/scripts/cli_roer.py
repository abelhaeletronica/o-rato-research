"""Interface de linha de comando e coordenação de lotes do Roer."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
import unicodedata

from inferencia_rato import verificar_ollama
from tqdm import tqdm
import yaml

from config_rato import (
    ENV_FILE_PADRAO, SCRIPT_DIR, SQLITE_BUSCA_PADRAO,
    TEXTOS_ENTRADA_PADRAO, carregar_env_local, indexacao_permitida,
)
from documentos_rato import anexar_jsonl
from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t
from orcamentos_roer import (
    MAX_RODADAS_SINTESE,
    MODELO_OLLAMA_PADRAO, MODELO_TERRA, ORCAMENTO_FICHA, ORCAMENTO_FICHA_TERRA,
    ORCAMENTO_LEITURA, ORCAMENTO_SINTESE, ORCAMENTOS_SINTESE_OLLAMA_JSON,
    ORCAMENTOS_SINTESE_TERRA, TEMPERATURA_OLLAMA_PADRAO,
)
from segmentacao_arrumar import CHUNK_MAX_WORDS, CHUNK_OVERLAP


@dataclass(frozen=True)
class Lote:
    arquivos: list[Path]
    saida: Path
    leituras: Path
    sqlite: Path


@dataclass(frozen=True)
class Modelos:
    leitura: str
    ficha: str
    formato: str


PASTAS_IGNORADAS_LOTE = {
    ".cache_indexador",
    ".embeddings",
    ".git",
    "__pycache__",
    "fichas",
    "rato",
}
STATUS_INTEGRIDADE_VALIDOS = {
    "bom-para-roer",
    "aceitavel-com-ressalvas",
    "ruim/duvidoso",
    "sem-integridade",
}


def listar_markdowns_para_roer(pasta: Path, recursivo: bool = False) -> list[Path]:
    """Lista Markdown de entrada, ignorando pastas geradas pelo próprio Rato."""
    padrao = "**/*.md" if recursivo else "*.md"
    return [
        caminho
        for caminho in sorted(pasta.glob(padrao))
        if caminho.is_file() and not any(parte in PASTAS_IGNORADAS_LOTE for parte in caminho.parts)
    ]


def status_integridade_markdown(caminho: Path) -> str:
    """Lê integridade-md.status do frontmatter, quando existir."""
    texto = caminho.read_text(encoding="utf-8", errors="replace")
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n?", texto, flags=re.DOTALL | re.MULTILINE)
    if not match:
        return "sem-integridade"
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return "sem-integridade"
    if not isinstance(meta, dict):
        return "sem-integridade"
    integridade = meta.get("integridade-md") or {}
    if not isinstance(integridade, dict):
        return "sem-integridade"
    status = str(integridade.get("status") or "sem-integridade")
    return status if status in STATUS_INTEGRIDADE_VALIDOS else "sem-integridade"


def filtrar_por_integridade(arquivos: list[Path], status_desejados: list[str]) -> list[Path]:
    if not status_desejados:
        return arquivos
    desejados = set(status_desejados)
    return [
        caminho
        for caminho in arquivos
        if status_integridade_markdown(caminho) in desejados
    ]


def validar_destinos_comparacao(leituras, fichas):
    raiz = Path.cwd().resolve() / ".rato" / "comparacoes"
    pasta = leituras.resolve().parent
    if (pasta.parent != raiz or leituras.resolve() != pasta / "leituras-brutas"
            or fichas.resolve() != pasta / "fichas-finais"):
        raise ValueError("Escolha duas pastas irmãs em .rato/comparacoes/<versão>/{leituras-brutas,fichas-finais}.")


def status_ok(status: str) -> bool:
    return status.startswith("ok")


def status_pulado(status: str) -> bool:
    return "pulado" in status


def resumo_lote(resultados: list[dict]) -> dict:
    resumo = {"concluidos": [], "incompletos": [], "revisao": [], "pulados": [], "problemas": []}
    for resultado in resultados:
        arquivo = resultado.get("arquivo", "documento")
        estado = resultado.get("estado_integridade")
        if status_pulado(resultado.get("status", "")) or estado == "pulado":
            resumo["pulados"].append(arquivo)
        elif estado == "requer_revisao":
            resumo["revisao"].append(arquivo)
            resumo["problemas"].append((arquivo, resultado.get("causa") or resultado.get("status", "requer revisão")))
        elif estado == "incompleto" or not status_ok(resultado.get("status", "")):
            resumo["incompletos"].append(arquivo)
            resumo["problemas"].append((arquivo, resultado.get("causa") or resultado.get("status", "incompleto")))
        else:
            resumo["concluidos"].append(arquivo)
    return resumo


def imprimir_resumo_lote(resultados: list[dict]) -> None:
    resumo = resumo_lote(resultados)
    print("\nResumo do lote:")
    print(f"  concluídos: {len(resumo['concluidos'])} | incompletos: {len(resumo['incompletos'])} | "
          f"requerem revisão: {len(resumo['revisao'])} | pulados: {len(resumo['pulados'])}")
    if resumo["problemas"]:
        print("  Documentos com problemas:")
        for arquivo, causa in resumo["problemas"]:
            print(f"    • {arquivo}: {causa}")
        if all(r.get("repetir_comando", True) for r in resultados):
            print("  Retomada: repita o mesmo comando; as etapas válidas do cache serão reaproveitadas.")


def imprimir_resultado_documento(resultado: dict) -> None:
    estado = resultado.get("estado_integridade")
    status = resultado.get("status", "")
    etapas = resultado.get("etapas_concluidas", [])
    pendentes = resultado.get("etapas_pendentes", [])
    indexada = "sim" if resultado.get("indexada") else "não"
    print(f"\n  Integridade: {estado or ('pulado' if status_pulado(status) else 'incompleto')}")
    print(f"  Etapas concluídas: {', '.join(etapas) if etapas else 'nenhuma'}")
    print(f"  Etapas pendentes: {', '.join(pendentes) if pendentes else 'nenhuma'}")
    if resultado.get("causa"):
        print(f"  Motivo: {resultado['causa']}")
    print(f"  Registro no catálogo: {indexada}")
    if estado in {"incompleto", "requer_revisao"} and resultado.get("repetir_comando", True):
        print("  Retomada: repita o mesmo comando; etapas válidas do cache serão reaproveitadas.")
    elif status_pulado(status):
        print(f"  Motivo: {resultado.get('causa', status)}")


def criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=t("roer.cli.desc"))
    parser.add_argument("--pasta",    default=str(TEXTOS_ENTRADA_PADRAO), help=t("roer.cli.pasta"))
    parser.add_argument("--saida", help=t("roer.cli.saida"))
    parser.add_argument("--leituras", default="fichas/leituras-brutas", help=t("roer.cli.leituras"))
    parser.add_argument("--modelo",   default=MODELO_OLLAMA_PADRAO, help=t("roer.cli.modelo"))
    parser.add_argument("--provedor-leitura", choices=("ollama", "openai"), default="ollama", help=t("roer.cli.prov_leitura"))
    parser.add_argument("--modelo-openai", default="gpt-6.1-terra", help=t("roer.cli.mod_openai"))
    parser.add_argument("--env-file", default=str(ENV_FILE_PADRAO), help=t("roer.cli.env_file"))
    parser.add_argument("--provedor-ficha", choices=("ollama", "openai"), default="ollama", help=t("roer.cli.prov_ficha"))
    parser.add_argument("--modelo-ficha-openai", default="gpt-6.1-terra", help=t("roer.cli.mod_ficha_openai"))
    parser.add_argument("--modelo-consolidacao", default=MODELO_OLLAMA_PADRAO, help=t("roer.cli.mod_cons"))
    parser.add_argument("--sqlite", default=str(SQLITE_BUSCA_PADRAO), help=t("roer.cli.sqlite"))
    parser.add_argument("--chunk-palavras", type=int, default=CHUNK_MAX_WORDS, help=t("roer.cli.chunk_palavras"))
    parser.add_argument("--chunk-sobreposicao", type=int, default=CHUNK_OVERLAP, help=t("roer.cli.chunk_sobrep"))
    parser.add_argument("--sintese-imanente", action="store_true",
                        help="Consolida as partes com passagens do mesmo original recuperadas pelo BGE-M3 do Arrumar.")
    parser.add_argument("--reusar-comparacao", metavar="VERSAO",
                        help="Usa exclusivamente os registros de leitura da biblioteca ou de outra comparação, sem reler.")
    parser.add_argument("--comparar", action="store_true", help="Grava uma versão isolada sem registrar os derivados no catálogo.")
    parser.add_argument("--somente-relacional", action="store_true",
                        help="Atualiza relações de uma ficha existente sem refazer a leitura imanente.")
    parser.add_argument("--relacional", action="store_true",
                        help="Acrescentar ou atualizar relações na ficha de um original já arrumado")
    parser.add_argument("--provedor-relacional", choices=("ollama", "openai"), default="ollama",
                        help="OpenAI envia consultas textuais e passagens selecionadas para interpretação")
    parser.add_argument("--sem-embeddings", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--sem-sqlite", action="store_true", help=t("roer.cli.sem_sqlite"))
    parser.add_argument("--modo", type=lambda valor: "leitura" if valor == "indexar" else valor,
                        choices=("completo", "leitura", "fichar"), default="completo", help=t("roer.cli.modo"))
    parser.add_argument("--workers",  type=int, default=1,  help=t("roer.cli.workers"))
    parser.add_argument("--forcar",   action="store_true",  help=t("roer.cli.forcar"))
    parser.add_argument("--limite",   type=int, default=0,  help=t("roer.cli.limite"))
    parser.add_argument("--arquivo",  default="",           help=t("roer.cli.arquivo"))
    parser.add_argument("--recursivo", action="store_true", help=t("roer.cli.recursivo"))
    parser.add_argument("--dry-run", action="store_true", help=t("roer.cli.dry_run"))
    parser.add_argument(
        "--integridade",
        nargs="+",
        choices=sorted(STATUS_INTEGRIDADE_VALIDOS),
        default=[],
        help=t("roer.cli.integridade"),
    )
    parser.add_argument("--orcamento-condensacao-openai", dest="orcamento_sintese_openai", nargs="+", type=int,
                        metavar="TOKENS", help=t("roer.cli.orc_sint_openai"))
    parser.add_argument("--retomar-condensacao-openai-na-rodada", dest="retomar_sintese_openai_na_rodada", type=int, default=1,
                        metavar="RODADA", help=t("roer.cli.retomar_rodada", orc=ORCAMENTO_SINTESE))
    parser.add_argument("--orcamento-ficha-openai", type=int,
                        metavar="TOKENS", help=t("roer.cli.orc_ficha_openai"))
    parser.add_argument("--retomar-apenas-ficha-final", action="store_true",
                        help=t("roer.cli.retomar_ficha"))
    parser.add_argument("--retomar-etapa-openai", metavar="ETAPA",
                        help="Retomar uma etapa OpenAI estruturada pelo identificador canônico")
    parser.add_argument("--orcamento-retomada-openai", type=int, metavar="TOKENS",
                        help="Teto de saída apenas para --retomar-etapa-openai")
    parser.add_argument("--contexto-leitura-ollama", type=int, default=8192, metavar="TOKENS")
    parser.add_argument("--orcamento-leitura-ollama", type=int, default=ORCAMENTO_LEITURA, metavar="TOKENS")
    parser.add_argument("--orcamento-leitura-openai", type=int, default=ORCAMENTO_LEITURA,
                        metavar="TOKENS", help=t("roer.cli.orc_leitura_openai"))
    parser.add_argument("--reutilizar-orcamentos-openai", action="store_true",
                        help=t("roer.cli.reutilizar_orc"))
    for etapa in ("leitura", "condensacao", "ficha"):
        parser.add_argument(f"--think-{etapa}-ollama", dest=f"think_{'sintese' if etapa == 'condensacao' else etapa}_ollama",
                            choices=("padrao", "on", "off"),
                            help=t("roer.cli.think", etapa=etapa))
    parser.add_argument("--temperatura-ficha-ollama", type=float)
    parser.add_argument("--somente-cache-leituras", action="store_true",
                        help=t("roer.cli.somente_cache"))
    parser.add_argument("--formato-geracao", choices=("auto", "json", "markdown"), default="auto",
                        help=t("roer.cli.formato"))
    parser.add_argument("--ficha-generativa-legada", action="store_true",
                        help="Executa a consolidação generativa anterior da ficha (opção legada)")
    parser.add_argument("--limite-contexto-consolidacao", type=int, metavar="TOKENS",
                        help="Limite de contexto confirmado para o modelo de ficha")
    parser.add_argument("--retomar-markdown-para-json", action="store_true",
                        help=t("roer.cli.retomar_md_json"))
    parser.add_argument("--orcamento-condensacao-ollama", dest="orcamento_sintese_ollama", type=int, nargs="+", metavar="TOKENS",
                        help=t("roer.cli.orc_sint_ollama"))
    parser.add_argument("--logs", type=Path, default=SCRIPT_DIR.parent / "logs")
    adicionar_argumento_idioma(parser)
    return parser


def validar_opcoes(parser, args):
    if args.reusar_comparacao:
        if (not args.comparar or not args.sintese_imanente or args.somente_relacional
                or not re.fullmatch(r"biblioteca|\d{8}-\d{6}-\d{6}", args.reusar_comparacao)):
            parser.error("--reusar-comparacao exige uma versão existente, --comparar e --sintese-imanente.")
        args.somente_cache_leituras = True
    if args.sintese_imanente:
        if (args.sem_sqlite or args.somente_relacional or args.ficha_generativa_legada or
                args.modo == "leitura" or args.formato_geracao == "markdown" or args.retomar_markdown_para_json):
            parser.error("--sintese-imanente exige JSON, índice documental e geração de ficha.")
        args.formato_geracao = "json"
    if args.somente_relacional:
        if args.forcar:
            parser.error("--somente-relacional é incompatível com --forcar.")
        args.relacional = True
        args.provedor_ficha = args.provedor_relacional
    if args.provedor_relacional == "openai" and not args.relacional:
        parser.error("--provedor-relacional openai exige --relacional.")
    if args.relacional:
        if args.modo != "completo" or args.sem_sqlite or not args.arquivo:
            parser.error("--relacional exige --arquivo, modo completo e SQLite.")
    if args.retomar_markdown_para_json:
        if args.modo != "fichar" or not args.arquivo or args.formato_geracao == "markdown":
            parser.error(t("roer.err.retomar_md_json"))
        args.formato_geracao = "json"
    terra = args.provedor_ficha == "openai" and args.modelo_ficha_openai == MODELO_TERRA
    if args.orcamento_sintese_openai is None:
        args.orcamento_sintese_openai = ORCAMENTOS_SINTESE_TERRA if terra else (ORCAMENTO_SINTESE,)
    if args.orcamento_ficha_openai is None:
        args.orcamento_ficha_openai = ORCAMENTO_FICHA_TERRA if terra else ORCAMENTO_FICHA
    orcamentos_locais = tuple(args.orcamento_sintese_ollama or ORCAMENTOS_SINTESE_OLLAMA_JSON)
    if any(limite <= 0 for limite in orcamentos_locais):
        parser.error(t("roer.err.orc_local"))
    if args.temperatura_ficha_ollama is not None and not 0 <= args.temperatura_ficha_ollama <= 2:
        parser.error(t("roer.err.temp"))
    if args.think_leitura_ollama not in (None, "padrao") and args.provedor_leitura != "ollama":
        parser.error(t("roer.err.think_leitura"))
    if args.provedor_ficha != "ollama" and (
        args.think_sintese_ollama not in (None, "padrao")
        or args.think_ficha_ollama not in (None, "padrao")
        or args.temperatura_ficha_ollama not in (None, 0.5)
    ):
        parser.error(t("roer.err.params_ollama"))
    leitura_nova = args.provedor_leitura == "ollama" and args.modelo == MODELO_OLLAMA_PADRAO
    consolidacao_nova = (args.provedor_ficha == "ollama"
                         and (args.modelo_consolidacao or args.modelo) == MODELO_OLLAMA_PADRAO)
    args.think_leitura_ollama = args.think_leitura_ollama or ("off" if leitura_nova else "padrao")
    args.think_sintese_ollama = args.think_sintese_ollama or ("off" if consolidacao_nova else "padrao")
    args.think_ficha_ollama = args.think_ficha_ollama or ("off" if consolidacao_nova else "padrao")
    if args.temperatura_ficha_ollama is None:
        args.temperatura_ficha_ollama = TEMPERATURA_OLLAMA_PADRAO if consolidacao_nova else 0.5
    if args.contexto_leitura_ollama <= 0 or args.orcamento_leitura_ollama <= 0:
        parser.error("Contexto e orçamento de leitura Ollama devem ser positivos")
    if args.orcamento_leitura_openai <= 0:
        parser.error(t("roer.err.orc_leitura"))
    if args.orcamento_ficha_openai <= 0:
        parser.error(t("roer.err.orc_ficha"))
    if args.retomar_apenas_ficha_final and (not args.arquivo or args.modo != "completo"):
        parser.error(t("roer.err.retomar_ficha"))
    if (args.retomar_etapa_openai is None) != (args.orcamento_retomada_openai is None):
        parser.error("--retomar-etapa-openai e --orcamento-retomada-openai exigem-se mutuamente")
    if args.retomar_etapa_openai is not None:
        etapa = args.retomar_etapa_openai
        if (not re.fullmatch(r"leitura_\d{4}|condensacao_r\d+_g\d+|ficha_final", etapa)
                or not args.arquivo or args.modo != "completo"
                or args.orcamento_retomada_openai <= 0
                or (etapa.startswith("leitura_") and args.provedor_leitura != "openai")
                or (not etapa.startswith("leitura_") and args.provedor_ficha != "openai")
                or args.retomar_apenas_ficha_final
                or args.retomar_sintese_openai_na_rodada != 1):
            parser.error("Retomada por etapa requer arquivo único, modo completo, provedor OpenAI e teto positivo")
    if any(n <= 0 for n in args.orcamento_sintese_openai):
        parser.error(t("roer.err.orc_sint"))
    if not 1 <= args.retomar_sintese_openai_na_rodada <= MAX_RODADAS_SINTESE:
        parser.error(t("roer.err.rodada_intervalo"))
    if args.retomar_sintese_openai_na_rodada > 1 and (
        args.provedor_ficha != "openai" or not args.arquivo or args.modo == "leitura"
    ):
        parser.error(t("roer.err.rodada_openai"))
    args.orcamento_sintese_ollama = orcamentos_locais


def preparar_lote(parser, args) -> Lote | None:
    if not args.saida:
        parser.error("--saida é obrigatório")

    pasta_entrada = Path(args.pasta)
    if not pasta_entrada.is_dir():
        parser.error(f"Pasta de entrada não encontrada: {pasta_entrada}")
    if not indexacao_permitida(pasta_entrada.resolve()) or not indexacao_permitida(pasta_entrada):
        # Recusa antes de qualquer geração: a fonte deve passar pelo Arrumar.
        parser.error(f"Textos ainda não aprovados não são roídos nem indexados: {pasta_entrada}")
    if args.comparar:
        if not args.arquivo or args.modo != "completo" or args.forcar:
            parser.error("--comparar exige um arquivo em modo completo sem --forcar.")
        try:
            validar_destinos_comparacao(Path(args.leituras), Path(args.saida))
        except ValueError as erro:
            parser.error(str(erro))
    pasta_saida   = Path(args.saida)
    pasta_leituras = Path(args.leituras)
    sqlite_busca_path = Path(args.sqlite)
    pasta_saida.mkdir(parents=True, exist_ok=True)
    pasta_leituras.mkdir(parents=True, exist_ok=True)
    # Seleção de arquivos antes das verificações para permitir prévia sem acionar modelos.
    if args.arquivo:
        nome = args.arquivo if args.arquivo.endswith(".md") else f"{args.arquivo}.md"
        alvo = pasta_entrada / nome
        if not alvo.is_file():
            parser.error(f"Arquivo não encontrado: {alvo}")
        arquivos = [alvo]
        arquivos = filtrar_por_integridade(arquivos, args.integridade)
        if not arquivos:
            print("Nenhum arquivo corresponde ao filtro de integridade informado.")
            return
    else:
        arquivos = [a for a in listar_markdowns_para_roer(pasta_entrada, recursivo=args.recursivo)
                    if indexacao_permitida(a)]
        arquivos = filtrar_por_integridade(arquivos, args.integridade)
        if not arquivos:
            print(f"Nenhum .md encontrado em {pasta_entrada}")
            return
        if args.limite:
            arquivos = arquivos[:args.limite]

    # Barreira do índice ativo (também para uso manual): fontes e destinos só
    # nos diretórios documentais autorizados, antes de acionar qualquer modelo.
    from config_rato import fonte_para_indexacao, pertence_ao_corpus, raiz_da_base_ativa
    raiz_ativa = None if args.sem_sqlite else raiz_da_base_ativa(sqlite_busca_path)
    if raiz_ativa is not None:
        def _relativo(caminho):
            try:
                return Path(caminho).absolute().relative_to(raiz_ativa)
            except ValueError:
                return None
        destinos = [] if args.comparar else [pasta_saida / "FICHA_x.md", pasta_leituras / "LEITURA_x.md"]
        recusados = [str(c) for grupo, validar in ((arquivos, fonte_para_indexacao), (destinos, pertence_ao_corpus))
                     for c in grupo if (rel := _relativo(c)) is None or not validar(rel)]
        if recusados:
            parser.error("Fora dos diretórios documentais autorizados do índice ativo: " + "; ".join(recusados))

    por_stem = {}
    for caminho in arquivos:
        # Os destinos são compartilhados pelo lote, inclusive em volumes que ignoram caixa.
        por_stem.setdefault(unicodedata.normalize("NFC", caminho.stem).casefold(), []).append(caminho)
    colisoes = [", ".join(map(str, grupo)) for grupo in por_stem.values() if len(grupo) > 1]
    if colisoes:
        parser.error("documentos com o mesmo nome de saída: " + "; ".join(colisoes))

    if args.dry_run:
        print(f"\n📚 {len(arquivos)} arquivo(s) selecionado(s)")
        if args.integridade:
            print(f"🩺 Integridade: {', '.join(args.integridade)}")
        if args.recursivo:
            print("📁 Busca de Markdown: recursiva")
        print("\nArquivos:")
        for caminho in arquivos:
            try:
                exibicao = caminho.relative_to(pasta_entrada)
            except ValueError:
                exibicao = caminho
            print(f"  - {exibicao}")
        return
    return Lote(arquivos, pasta_saida, pasta_leituras, sqlite_busca_path)


def preparar_modelos(parser, args, verificar_ollama) -> Modelos | None:
    modelo_leitura = args.modelo_openai if args.provedor_leitura == "openai" else args.modelo
    modelo_ficha = args.modelo_ficha_openai if args.provedor_ficha == "openai" else (args.modelo_consolidacao or args.modelo)
    formato = args.formato_geracao
    if formato == "auto":
        aprovados = {"ollama": MODELO_OLLAMA_PADRAO, "openai": MODELO_TERRA}
        if (modelo_leitura != aprovados[args.provedor_leitura]
                or (args.modo != "leitura" and modelo_ficha != aprovados[args.provedor_ficha])):
            formato = "markdown"
    if args.retomar_etapa_openai and formato != "json":
        parser.error("Retomada por etapa exige --formato-geracao json")
    if not args.somente_relacional and formato == "markdown" and args.modo in {"completo", "fichar"} and not args.ficha_generativa_legada:
        parser.error("Ficha programática exige --formato-geracao json; para Markdown use --ficha-generativa-legada")
    if args.limite_contexto_consolidacao is not None and args.limite_contexto_consolidacao <= 0:
        parser.error("--limite-contexto-consolidacao deve ser positivo")
    if (args.modo in {"completo", "leitura"} and args.provedor_leitura == "ollama"
            and not args.somente_relacional and not args.somente_cache_leituras and not verificar_ollama(args.modelo)):
        return None
    if not args.somente_relacional and args.modo in {"completo", "leitura"} and args.provedor_leitura == "openai" and not os.environ.get("OPENAI_API_KEY"):
        print("❌ OPENAI_API_KEY não configurada. Defina no ambiente ou em --env-file.")
        return None
    if args.modo in {"completo", "fichar"} and args.provedor_ficha == "ollama" and modelo_ficha and not verificar_ollama(modelo_ficha):
        return None
    if ((args.modo in {"completo", "fichar"} and args.provedor_ficha == "openai")
            or (args.relacional and args.provedor_relacional == "openai")) and not os.environ.get("OPENAI_API_KEY"):
        print("❌ OPENAI_API_KEY não configurada. Defina no ambiente ou em --env-file.")
        return None
    return Modelos(modelo_leitura, modelo_ficha, formato)


def anunciar_lote(args, lote, modelos):
    print(f"\n📚 {len(lote.arquivos)} arquivo(s) encontrado(s)")
    print(
        f"🤖 Leitura: {args.provedor_leitura}:{modelos.leitura} | "
        f"Ficha: {args.provedor_ficha}:{modelos.ficha} | Workers: {args.workers}"
    )
    print(f"🧩 Chunk max words: {args.chunk_palavras} | Chunk overlap: {args.chunk_sobreposicao}")
    if args.somente_relacional:
        print(f"Atualizar relações da ficha existente ({args.provedor_relacional})")
    elif args.relacional:
        print(f"Leitura imanente → busca BGE-M3 local → leitura relacional ({args.provedor_relacional})")
    else:
        print("🧠 Leitura bruta → síntese imanente com BGE-M3" if args.sintese_imanente
              else "🧠 Pipeline mínimo: leituras-brutas → ficha final")
    print(f"⚙️  Modo: {args.modo}")
    if args.integridade:
        print(f"🩺 Integridade: {', '.join(args.integridade)}")
    if args.recursivo:
        print("📁 Busca de Markdown: recursiva")
    print(f"📝 Leituras: {lote.leituras} | Fichas: {lote.saida}\n")
    if not args.sem_sqlite and args.modo != "fichar":
        print(f"🔎 Catálogo de proveniência: {lote.sqlite}\n")
    print("🧠 Memória conceitual: desativada no roer.py\n")


def parametros_documento(args, lote, modelos, ctx_exec):
    """As execuções sequencial e paralela usam exatamente as mesmas opções."""
    pensar = {"padrao": None, "on": True, "off": False}
    parametros_retomada = ({"etapa_retomada_openai": args.retomar_etapa_openai,
                            "orcamento_retomada_openai": args.orcamento_retomada_openai}
                           if args.retomar_etapa_openai else {})
    return dict(
        pasta_saida=lote.saida,
        pasta_leituras=lote.leituras,
        modelo=modelos.leitura,
        modelo_consolidacao=modelos.ficha,
        provedor_ficha=args.provedor_ficha,
        sqlite_busca_path=lote.sqlite,
        indexar_sqlite=not args.sem_sqlite,
        modo=args.modo,
        forcar=args.forcar,
        chunk_palavras=args.chunk_palavras,
        chunk_sobreposicao=args.chunk_sobreposicao,
        provedor_leitura=args.provedor_leitura,
        orcamentos_openai=tuple(args.orcamento_sintese_openai),
        retomar_na_rodada=args.retomar_sintese_openai_na_rodada,
        somente_cache_sinteses=args.retomar_apenas_ficha_final,
        orcamento_ficha_openai=args.orcamento_ficha_openai,
        orcamento_leitura_openai=args.orcamento_leitura_openai,
        reutilizar_orcamentos_openai=args.reutilizar_orcamentos_openai,
        think_leitura=pensar[args.think_leitura_ollama],
        think_sintese=pensar[args.think_sintese_ollama],
        think_ficha=pensar[args.think_ficha_ollama],
        temperatura_ficha_ollama=args.temperatura_ficha_ollama,
        somente_cache_leituras=args.somente_cache_leituras,
        formato_saida=modelos.formato,
        orcamentos_locais=args.orcamento_sintese_ollama,
        retomar_markdown=args.retomar_markdown_para_json,
        ctx_execucao=ctx_exec,
        limite_contexto_consolidacao=args.limite_contexto_consolidacao,
        contexto_leitura_ollama=args.contexto_leitura_ollama,
        orcamento_leitura_ollama=args.orcamento_leitura_ollama,
        ficha_generativa_legada=args.ficha_generativa_legada,
        relacional=args.relacional,
        provedor_relacional=args.provedor_relacional,
        somente_relacional=args.somente_relacional,
        comparar=args.comparar,
        sintese_imanente=args.sintese_imanente,
        reusar_comparacao=args.reusar_comparacao,
        **parametros_retomada,
    )


def executar_lote(lote, workers, processar, parametros):
    resultados = []

    def registrar(r):
        resultados.append(r)
        status = "✅" if status_ok(r["status"]) else ("⏭️" if status_pulado(r["status"]) else "❌")
        tqdm.write(f"  {status} {r['arquivo']} — {r['status']}")
        imprimir_resultado_documento(r)

    if workers == 1:
        for caminho in tqdm(lote.arquivos, desc="Processando", unit="doc"):
            registrar(processar(caminho, **parametros))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futuros = [pool.submit(processar, caminho, **parametros) for caminho in lote.arquivos]
            for futuro in tqdm(as_completed(futuros), total=len(futuros), desc="Processando"):
                registrar(futuro.result())
    return resultados


def finalizar_lote(args, lote, modelos, ctx_exec, resultados, inicio_execucao, metricas_recursos):
    modelo_leitura, modelo_ficha = modelos.leitura, modelos.ficha
    pasta_leituras, pasta_saida = lote.leituras, lote.saida
    resumo = resumo_lote(resultados)
    ok = len(resumo["concluidos"])
    pulados = len(resumo["pulados"])
    revisao = len(resumo["revisao"])
    incompletos = len(resumo["incompletos"])
    erros = revisao + incompletos
    partes_processadas = sum(int(r.get("chunks", 0)) for r in resultados if status_ok(r["status"]))
    duracao = time.perf_counter() - inicio_execucao
    custo_estimado = ctx_exec.custo_texto_usd

    log_dir = args.logs
    log_dir.mkdir(parents=True, exist_ok=True)
    registro_execucao = {
        "data": datetime.now().isoformat(timespec="seconds"), "modo": args.modo,
        "documentos": [{"arquivo": r["arquivo"], "status": r["status"],
                        "estado_integridade": r.get("estado_integridade"), "chunks": r.get("chunks", 0)}
                       for r in resultados],
        "modelos": {"leitura": f"{args.provedor_leitura}:{modelo_leitura}",
                    "ficha": f"{args.provedor_ficha}:{modelo_ficha}"},
        "metricas_etapas": list(ctx_exec.metricas_etapas),
        "metricas_recursos": metricas_recursos,
        "custos_openai_estimados_usd": round(custo_estimado, 8) if custo_estimado is not None else None,
    }
    with (log_dir / "roer-integridade.jsonl").open("a", encoding="utf-8") as arquivo_log:
        arquivo_log.write(json.dumps(registro_execucao, ensure_ascii=False) + "\n")

    print(f"\n{'─'*50}")
    print(f"✅ Concluídos: {ok}  ⚠️  Revisão: {revisao}  ❌ Incompletos: {incompletos}  ⏭️  Pulados: {pulados}")
    if resumo["problemas"]:
        imprimir_resumo_lote(resultados)
    print(f"🧩 Partes processadas: {partes_processadas}")
    print(f"📁 Leituras salvas em: {pasta_leituras.resolve()}")
    print(f"📁 Fichas salvas em: {pasta_saida.resolve()}")
    print("🧠 Memória conceitual: desativada no roer.py")
    print(f"⏱️  Tempo total: {int(duracao // 60)}m {int(duracao % 60)}s")

    uso_exec = ctx_exec.uso_openai
    if uso_exec["chamadas_texto"]:
        print(f"🌐 OpenAI: {uso_exec['chamadas_texto']} chamada(s) de texto")
        print(
            f"🔢 Tokens: entrada {uso_exec['tokens_entrada']} | "
            f"saída {uso_exec['tokens_saida']}"
        )
        if custo_estimado is None:
            print("💵 Custo estimado: indisponível para um dos modelos escolhidos")
        else:
            print(f"💵 Custo estimado: US$ {custo_estimado:.6f}")

        registro_uso = {
            "tipo_registro": "resumo_derivado", "execucao_id": ctx_exec.execucao_id,
            "eventos": ctx_exec.log_eventos_uso.name, "falhas_registro_uso": ctx_exec.falhas_registro_uso,
            "data": datetime.now().isoformat(timespec="seconds"),
            "modo": args.modo,
            "documentos_processados": ok,
            "partes_processadas": partes_processadas,
            "duracao_segundos": round(duracao, 2),
            "provedor_leitura": args.provedor_leitura,
            "modelo_leitura": modelo_leitura,
            "provedor_ficha": args.provedor_ficha,
            "modelo_ficha": modelo_ficha,
            **uso_exec,
            "custo_estimado_usd": round(custo_estimado, 8) if custo_estimado is not None else None,
            "metricas_recursos": metricas_recursos,
        }
        anexar_jsonl(log_dir / "uso-openai.jsonl", registro_uso)
        print(f"🧾 Uso registrado em: {(log_dir / 'uso-openai.jsonl').resolve()}")

    problemas = [r for r in resultados if r.get("estado_integridade") in {"incompleto", "requer_revisao"}]
    if problemas:
        print("\nDocumentos que exigem atenção:")
        for r in problemas:
            causa = r.get("causa") or r.get("status")
            print(f"  • {r['arquivo']}: {r.get('estado_integridade')} — {causa}")
        if all(r.get("repetir_comando", True) for r in problemas):
            print("Repita o mesmo comando para retomar; etapas válidas do cache serão reutilizadas.")


    return int(bool(erros or ctx_exec.falhas_registro_uso))


def executar(*, criar_contexto, criar_monitor, verificar_ollama, processar_documento):
    inicio_execucao = time.perf_counter()
    aplicar_idioma_cli()
    parser = criar_parser()
    args = parser.parse_args()
    validar_opcoes(parser, args)
    carregar_env_local(Path(args.env_file))
    ctx_exec = criar_contexto(log_eventos_uso=args.logs / "uso-openai-eventos.jsonl")
    lote = preparar_lote(parser, args)
    if lote is None:
        return
    modelos = preparar_modelos(parser, args, verificar_ollama)
    if modelos is None:
        return 2
    anunciar_lote(args, lote, modelos)
    parametros = parametros_documento(args, lote, modelos, ctx_exec)
    if args.provedor_leitura == "ollama" or args.provedor_ficha == "ollama":
        try:
            ctx_exec.monitor = criar_monitor().start()
        except (RuntimeError, OSError):
            ctx_exec.monitor = None
    try:
        resultados = executar_lote(lote, args.workers, processar_documento, parametros)
    finally:
        monitor = ctx_exec.monitor
        ctx_exec.monitor = None
        metricas = monitor.close() if monitor else None
    return finalizar_lote(args, lote, modelos, ctx_exec, resultados, inicio_execucao, metricas)
