"""
O Rato: biblioteca · rastros · toca

Menu interativo para os scripts operacionais em rato/scripts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Optional

from config_rato import (
    EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO, descoberta_permitida, ficheiro_regular,
    PDFS_PADRAO as _PDFS_PADRAO_PATH,
    REPO_ROOT as PROJECT_ROOT,
    SCRIPT_DIR,
    TEXTOS_ENTRADA_PADRAO as _TEXTOS_ENTRADA_PADRAO_PATH,
    TEXTOS_POR_LIMPAR_PADRAO as _TEXTOS_POR_LIMPAR_PADRAO_PATH,
)
import interface_toca as ui
from i18n_rato import definir_idioma, obter_idioma, t
from orcamentos_roer import (
    MODELO_OLLAMA_PADRAO,
    MODELO_TERRA,
)
from perfis_rato import (
    compor_comando_digerir,
    compor_comando_farejar_buscar,
    compor_comando_farejar_conceituar,
    compor_comando_roer,
    modelo_embedding_padrao,
    modelo_padrao_etapa,
    opcoes_farejar_conceitos,
    resolver_provedores_farejar,
)

from rich.console import Console
from rich.panel import Panel
from rich.table import Table


console = Console()

PYTHON = os.environ.get("RATO_PYTHON") or sys.executable or "python3"
TEXTOS_PADRAO = str(_TEXTOS_ENTRADA_PADRAO_PATH)
TEXTOS_POR_LIMPAR_PADRAO = str(_TEXTOS_POR_LIMPAR_PADRAO_PATH)
PDFS_PADRAO = str(_PDFS_PADRAO_PATH)


RATO_ASCII = r"""
                  .*+
                 #%#+
           .+***%@#%. ##**
   .. ###*+@@@@@@@@##@@@@@=.
 +@@@@@@@@@. @@@@@%%@*@@@@*...****++++.
 #@@@@@@@@@@@@@@@@@@%@***@@@@@@@@@@@@@@@++.
  *@@@@@@@@@@@@@@@@@@%@@@@@@@@@@@@@@@@@@@@@+*.
   .**##*@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@#.
       .++=@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@#                     .  *++*+++.
           .+@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@*:              ..***@@@++++++++=
             *@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@#*           +**@@***..
             .+@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@*.        .*@@**
             .+@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@#=       +*@**
             =@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@#      *+@**.
            ==@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@#.+   :+@+*
          .+@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@#%  .+@@#
         +@@@@@@++++++*+=+=@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@*
    .==+@@@=**#.     *##@: .++@@@@@@@@@@@@@@@@@@@@@@@@@***.
   .++===+      .+*###%#=     .=+##*****=++@@@@@@##...
                                .+*****+**+++.
"""


def cabecalho(titulo: Optional[str] = None) -> None:
    ui.definir_secao(titulo)
    console.clear()
    if ui.ativa():
        marca = "T O C A" + (f"    /    {' '.join(titulo.upper())}" if titulo else "")
        console.print(f"[bold #efbd87 on #263638] {marca} [/]")
        return
    console.print(f"[green]{RATO_ASCII}[/green]")
    subtitulo = t("toca.subtitulo")
    if titulo:
        subtitulo = f"{subtitulo}\n[bold]{titulo}[/bold]"
    console.print(Panel.fit("[bold]O RATO[/bold]\n" + subtitulo, border_style="green"))


def pausar() -> None:
    console.input(f"\n[green]{t('comum.pausar')}[/green]")


def perguntar(texto: str, padrao: Optional[str] = None) -> str:
    if ui.ativa():
        valor = ui.texto(texto if padrao is None else f"{texto}  ({padrao})", padrao)
        if valor is not ui.INDISPONIVEL:
            return (valor or "").strip() or (padrao or "")
    sufixo = f" [dim]({padrao})[/dim]" if padrao is not None else ""
    valor = console.input(f"[green]{texto}[/green]{sufixo}: ").strip()
    return valor or (padrao or "")


def confirmar(texto: str, padrao: bool = False) -> bool:
    if ui.ativa():
        valor = ui.sim_nao(texto, padrao)
        if valor is not ui.INDISPONIVEL:
            return bool(valor)
    opcoes = "S/n" if padrao else "s/N"
    resposta = console.input(f"[yellow]{texto}[/yellow] [{opcoes}] ").strip().lower()
    if not resposta:
        return padrao
    return resposta in {"s", "sim", "y", "yes"}


def _escolher_tui(texto: str, itens: list[dict], padrao: str, opcoes: dict[str, str],
                  arte: Optional[str] = None) -> Optional[str]:
    """Menu Textual; Esc devolve '0' quando existe, senão o padrão."""
    if not ui.ativa():
        return None
    cancelar = "0" if "0" in opcoes else ("voltar" if "voltar" in opcoes else padrao)
    valor = ui.escolher(texto, itens, padrao, cancelar, arte)
    return None if valor is ui.INDISPONIVEL else valor


def escolher(texto: str, opcoes: dict[str, str], padrao: str) -> str:
    itens = [{"valor": c, "etiqueta": f"{c}  {d}", "atalho": c if len(c) == 1 else None}
             for c, d in opcoes.items()]
    valor = _escolher_tui(texto, itens, padrao, opcoes)
    if valor is not None:
        return valor
    console.print(f"\n[bold]{texto}[/bold]")
    for chave, descricao in opcoes.items():
        marca = f" [dim]({t('comum.padrao')})[/dim]" if chave == padrao else ""
        console.print(f"  ({chave}) {descricao}{marca}")
    while True:
        escolha = perguntar(t("comum.escolha"), padrao).lower()
        if escolha in opcoes:
            return escolha
        console.print(f"[red]{t('comum.opcao_desconhecida')}[/red]")


def escolher_numerado(texto: str, opcoes: dict[str, str], padrao: str) -> str:
    chaves = list(opcoes.keys())
    numeros = {str(i): chave for i, chave in enumerate(chaves, start=1)}
    itens = [{"valor": c, "etiqueta": f"{n}  {opcoes[c]}", "atalho": n if len(n) == 1 else None}
             for n, c in numeros.items()]
    valor = _escolher_tui(texto, itens, padrao, opcoes)
    if valor is not None:
        return valor

    console.print(f"\n[bold]{texto}[/bold]")
    for numero, chave in numeros.items():
        marca = f" [dim]({t('comum.padrao')})[/dim]" if chave == padrao else ""
        console.print(f"  ({numero}) {opcoes[chave]}{marca}")

    padrao_numero = next(numero for numero, chave in numeros.items() if chave == padrao)
    while True:
        escolha = perguntar(t("comum.numero_ou_opcao"), padrao_numero).lower()
        if escolha in numeros:
            return numeros[escolha]
        if escolha in opcoes:
            return escolha
        console.print(f"[red]{t('comum.opcao_desconhecida')}[/red]")


def escolher_por_inicial(texto: str, opcoes: dict[str, str], padrao: str, *,
                          atalhos: Optional[dict[str, str]] = None) -> str:
    teclas = {c: (atalhos or {}).get(c, c[0]).lower() for c in opcoes}
    iniciais: dict[str, str] = {}
    for chave in opcoes:
        inicial = teclas[chave]
        if inicial in iniciais:
            raise ValueError(f"Inicial repetida nas opções: {inicial}")
        iniciais[inicial] = chave

    itens = [{"valor": c, "etiqueta": f"{teclas[c]}  {c} - {d}", "atalho": teclas[c]}
             for c, d in opcoes.items()]
    valor = _escolher_tui(texto, itens, padrao, opcoes)
    if valor is not None:
        return valor

    console.print(f"\n[bold]{texto}[/bold]")
    for chave, descricao in opcoes.items():
        inicial = teclas[chave]
        marca = f" [dim]({t('comum.padrao')})[/dim]" if chave == padrao else ""
        console.print(f"  ({inicial}) {chave} - {descricao}{marca}")

    padrao_inicial = teclas[padrao]
    while True:
        escolha = perguntar(t("comum.inicial_ou_opcao"), padrao_inicial).lower()
        if escolha in iniciais:
            return iniciais[escolha]
        if escolha in opcoes:
            return escolha
        console.print(f"[red]{t('comum.opcao_desconhecida')}[/red]")


def script(nome: str) -> str:
    return str(SCRIPT_DIR / nome)


def formatar_comando(args: list[str]) -> str:
    return " ".join(shlex.quote(parte) for parte in args)


def ambiente_subprocesso() -> dict[str, str]:
    """Retorna ambiente para subprocessos propagando o idioma da interface."""
    env = dict(os.environ)
    env["RATO_IDIOMA"] = obter_idioma()
    return env


def rodar(args: list[str], *, confirmar_antes: bool = True, pausar_sucesso: bool = True) -> Optional[int]:
    console.print("\n[bold green]$ " + formatar_comando(args) + "[/bold green]\n")
    if confirmar_antes and not confirmar(t("comum.executar_comando")):
        console.print(f"[dim]{t('comum.comando_cancelado')}[/dim]")
        pausar()
        return None
    resultado = subprocess.run(args, cwd=PROJECT_ROOT, env=ambiente_subprocesso())
    if pausar_sucesso or resultado.returncode:
        pausar()
    return resultado.returncode




def adicionar_flag(args: list[str], pergunta: str, flag: str, padrao: bool = False) -> None:
    if confirmar(pergunta, padrao):
        args.append(flag)


def caminho_no_projeto(caminho: str) -> Path:
    path = Path(caminho).expanduser()
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


def arquivos_markdown(pasta: str) -> list[Path]:
    base = caminho_no_projeto(pasta)
    if not base.is_dir():
        return []
    return sorted(
        (
            path for path in base.iterdir()
            if path.is_file() and not path.name.startswith(".") and path.suffix.lower() == ".md"
        ),
        key=lambda path: path.name.lower(),
    )


def arquivos_com_extensao(pasta: str, extensoes: tuple[str, ...], recursivo: bool = False) -> list[Path]:
    base = caminho_no_projeto(pasta)
    if not base.is_dir():
        return []
    extensoes_normalizadas = tuple(ext.lower() for ext in extensoes)
    return sorted(
        (
            path
            for path in (base.rglob("*") if recursivo else base.iterdir())
            if path.is_file()
            and not any(parte.startswith(".") for parte in path.relative_to(base).parts)
            and path.suffix.lower() in extensoes_normalizadas
        ),
        key=lambda path: path.name.lower(),
    )


def caminho_para_comando(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def markdown_convertido_para(entrada: str, saida: str) -> str:
    """Retorna o alvo de catalogação esperado depois de converter PDF(s)."""
    from converter import destino_pdf_unico

    entrada_path = caminho_no_projeto(entrada)
    saida_path = caminho_no_projeto(saida)
    if entrada_path.suffix.lower() == ".pdf":
        return caminho_para_comando(destino_pdf_unico(entrada_path, saida_path))
    return caminho_para_comando(saida_path)


def adicionar_opcoes_docling(args: list[str]) -> None:
    """Acrescenta ao comando as opções de desempenho do Docling."""
    dispositivo = escolher_numerado(
        t("toca.docling.dispositivo"),
        {
            "auto": t("toca.docling.auto"),
            "cpu": t("toca.docling.cpu"),
        },
        "auto",
    )
    timeout = perguntar(t("toca.docling.timeout"), "1200")
    args.extend(["--device", dispositivo, "--timeout", timeout])


def selecionar_com_setas(titulo: str, itens: list[str], *, inicial: int = 0) -> Optional[int]:
    if ui.ativa():
        valor = ui.selecionar(titulo, itens, inicial)
        if valor is not ui.INDISPONIVEL:
            return valor
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return -1

    try:
        import curses
    except ImportError:
        return -1

    def desenhar(stdscr: "curses.window") -> Optional[int]:
        curses.curs_set(0)
        stdscr.keypad(True)
        selecionado = inicial
        topo = 0

        while True:
            altura, largura = stdscr.getmaxyx()
            visiveis = max(1, altura - 4)
            topo = min(topo, max(0, len(itens) - visiveis))
            if selecionado < topo:
                topo = selecionado
            elif selecionado >= topo + visiveis:
                topo = selecionado - visiveis + 1

            stdscr.erase()
            stdscr.addnstr(0, 0, titulo, largura - 1, curses.A_BOLD)
            stdscr.addnstr(1, 0, t("comum.setas_ajuda"), largura - 1)

            for linha, item in enumerate(itens[topo : topo + visiveis], start=3):
                indice = topo + linha - 3
                marcador = "› " if indice == selecionado else "  "
                atributo = curses.A_REVERSE if indice == selecionado else curses.A_NORMAL
                stdscr.addnstr(linha, 0, marcador + item, largura - 1, atributo)

            tecla = stdscr.getch()
            if tecla in (curses.KEY_UP, ord("k")):
                selecionado = max(0, selecionado - 1)
            elif tecla in (curses.KEY_DOWN, ord("j")):
                selecionado = min(len(itens) - 1, selecionado + 1)
            elif tecla in (curses.KEY_HOME,):
                selecionado = 0
            elif tecla in (curses.KEY_END,):
                selecionado = len(itens) - 1
            elif tecla in (curses.KEY_NPAGE,):
                selecionado = min(len(itens) - 1, selecionado + visiveis)
            elif tecla in (curses.KEY_PPAGE,):
                selecionado = max(0, selecionado - visiveis)
            elif tecla in (10, 13, curses.KEY_ENTER):
                return selecionado
            elif tecla in (27, ord("q")):
                return None

    try:
        return curses.wrapper(desenhar)
    except curses.error:
        return -1


def selecionar_arquivo_markdown(pasta: str, *, titulo: Optional[str] = None) -> Optional[str]:
    arquivos = arquivos_markdown(pasta)
    if not arquivos:
        console.print(f"[yellow]{t('toca.sel_md.sem_arquivos')}[/yellow]")
        return perguntar(t("toca.sel_md.arquivo_especifico"))

    itens = [t("toca.sel_md.todos")] + [path.name for path in arquivos]
    indice = selecionar_com_setas(titulo or t("toca.sel_md.titulo"), itens)
    if indice is None:
        return None
    if indice == -1:
        console.print(f"\n[bold]{t('toca.sel_md.lista')}[/bold]")
        for numero, item in enumerate(itens):
            console.print(f"  [{numero}] {item}")
        while True:
            escolha = perguntar(t("toca.sel_md.numero"), "0")
            if escolha.isdigit() and 0 <= int(escolha) < len(itens):
                indice = int(escolha)
                break
            console.print(f"[red]{t('comum.numero_invalido')}[/red]")

    if indice == 0:
        return ""
    return arquivos[indice - 1].name


def selecionar_alvo_em_pasta(
    titulo: str,
    pasta_padrao: str,
    extensoes: tuple[str, ...],
    rotulo_todos: str,
    prompt_manual: str,
    recursivo: bool = False,
) -> Optional[str]:
    pasta = perguntar(t("comum.pasta_listar"), pasta_padrao)
    raiz = caminho_no_projeto(pasta)
    atual = raiz
    while True:
        arquivos = arquivos_com_extensao(str(atual), extensoes)
        pastas = sorted(
            (path for path in atual.iterdir() if path.is_dir() and not path.name.startswith(".")),
            key=lambda path: path.name.lower(),
        ) if recursivo and atual.is_dir() else []
        if not arquivos and not pastas:
            console.print(f"[yellow]{t('comum.sem_compativeis')}[/yellow]")
            return perguntar(prompt_manual, caminho_para_comando(atual))

        itens = [rotulo_todos] + [path.name for path in arquivos]
        itens += [t("toca.cacar.subpasta", nome=path.name) for path in pastas]
        if atual != raiz:
            itens.append(t("toca.cacar.pasta_anterior"))
        indice = selecionar_com_setas(f"{titulo} — {caminho_para_comando(atual)}", itens)
        if indice is None:
            return None
        if indice == -1:
            console.print(f"\n[bold]{titulo} — {caminho_para_comando(atual)}[/bold]")
            for numero, item in enumerate(itens):
                console.print(f"  [{numero}] {item}")
            while True:
                escolha = perguntar(t("comum.numero"), "0")
                if escolha.isdigit() and 0 <= int(escolha) < len(itens):
                    indice = int(escolha)
                    break
                console.print(f"[red]{t('comum.numero_invalido')}[/red]")

        if indice == 0:
            return caminho_para_comando(atual)
        if indice <= len(arquivos):
            return caminho_para_comando(arquivos[indice - 1])
        if indice <= len(arquivos) + len(pastas):
            atual = pastas[indice - len(arquivos) - 1]
        else:
            atual = atual.parent


def selecionar_arquivo_em_pasta(
    titulo: str,
    pasta_padrao: str,
    extensoes: tuple[str, ...],
    prompt_manual: str,
) -> Optional[str]:
    pasta = perguntar(t("comum.pasta_listar"), pasta_padrao)
    arquivos = arquivos_com_extensao(pasta, extensoes)
    if not arquivos:
        console.print(f"[yellow]{t('comum.sem_compativeis')}[/yellow]")
        return perguntar(prompt_manual)

    itens = [path.name for path in arquivos]
    indice = selecionar_com_setas(titulo, itens)
    if indice is None:
        return None
    if indice == -1:
        console.print(f"\n[bold]{titulo}[/bold]")
        for numero, item in enumerate(itens, start=1):
            console.print(f"  [{numero}] {item}")
        while True:
            escolha = perguntar(t("comum.numero"), "1")
            if escolha.isdigit() and 1 <= int(escolha) <= len(itens):
                indice = int(escolha) - 1
                break
            console.print(f"[red]{t('comum.numero_invalido')}[/red]")

    return caminho_para_comando(arquivos[indice])


def verificar_dependencias_pdf() -> bool:
    """Verifica antes da conversão se o interpretador selecionado possui requirements-pdf.txt."""
    codigo = (
        "import importlib.util, sys; "
        "req = ('yaml', 'pypdf', 'fontTools', 'pypdfium2', 'PIL'); "
        "faltando = [m for m in req if importlib.util.find_spec(m) is None]; "
        "print(sys.executable); "
        "print(','.join(faltando)); "
        "sys.exit(1 if faltando else 0)"
    )
    resultado = subprocess.run([PYTHON, "-c", codigo], text=True, capture_output=True)
    if resultado.returncode == 0:
        return True
    linhas = [linha.strip() for linha in resultado.stdout.splitlines() if linha.strip()]
    exe = linhas[0] if linhas else PYTHON
    faltando = linhas[1] if len(linhas) > 1 else ""
    if obter_idioma() == "pt":
        console.print(f"\n[red]Ambiente Python incompatível para CONVERTER:[/red] {exe}")
        if faltando:
            console.print(f"[yellow]Módulos ausentes:[/yellow] {faltando}")
        console.print(
            "Recuperação: defina RATO_PYTHON=/caminho/para/venv/bin/python, "
            "ative um virtualenv ou instale rato/scripts/requirements-pdf.txt nesse Python."
        )
    else:
        console.print(f"\n[red]Incompatible Python environment for CONVERTER:[/red] {exe}")
        if faltando:
            console.print(f"[yellow]Missing modules:[/yellow] {faltando}")
        console.print(
            "Recovery: set RATO_PYTHON=/path/to/venv/bin/python, "
            "activate a virtualenv, or install rato/scripts/requirements-pdf.txt in that Python."
        )
    return False


def menu_cacar() -> None:
    cabecalho("CAÇAR")
    console.print(f"{t('toca.cacar.desc')}\n")
    opcoes = {
        "1": t("toca.cacar.op1"),
        "2": t("toca.cacar.op2"),
        "3": t("toca.cacar.op3"),
        "4": t("toca.cacar.op4"),
        "5": t("toca.cacar.op5"),
        "6": t("toca.cacar.op6"),
        "0": t("toca.voltar"),
    }
    escolha = escolher(t("toca.cacar.etapa"), opcoes, "1")
    if escolha == "0":
        return

    if escolha == "6":
        entrada = selecionar_arquivo_em_pasta(
            t("toca.cacar.escolher_md_fonte"), "fontes/Markdown", (".md", ".markdown"),
            t("toca.cacar.md_caminho"),
        )
        if entrada:
            rodar([PYTHON, script("importar_markdown.py"), "--", entrada])
        return

    if escolha == "5":
        entrada = selecionar_alvo_em_pasta(
            t("toca.cacar.escolher_epub"), "fontes/EPUB", (".epub",),
            t("toca.cacar.todos_epubs"), t("toca.cacar.epub_manual"), recursivo=True,
        )
        if not entrada:
            return
        saida = perguntar(t("toca.cacar.pasta_saida_md"), TEXTOS_POR_LIMPAR_PADRAO)
        converter = [PYTHON, script("converter_epub.py"), entrada, "--saida", saida, "--catalogar"]
        adicionar_flag(converter, t("toca.cacar.forcar_reconv"), "--forcar")
        rodar(converter)
        return

    if escolha in ("1", "4") and not verificar_dependencias_pdf():
        return

    if escolha == "1":
        entrada = selecionar_alvo_em_pasta(
            t("toca.cacar.escolher_pdf"),
            PDFS_PADRAO,
            (".pdf",),
            t("toca.cacar.todos_pdfs"),
            t("toca.cacar.pdf_manual"),
            recursivo=True,
        )
        if not entrada:
            return
        args = [PYTHON, script("converter.py"), entrada, "--saida", perguntar(t("toca.cacar.pasta_saida"), TEXTOS_POR_LIMPAR_PADRAO)]
        adicionar_opcoes_docling(args)
        adicionar_flag(args, t("toca.cacar.forcar_reconv"), "--forcar")
        adicionar_flag(args, t("toca.cacar.ocr"), "--com-ocr")
        limite = perguntar(t("toca.cacar.limite_pdfs"))
        if limite:
            args.extend(["--limite", limite])
        rodar(args)
        return

    if escolha == "2":
        alvo = selecionar_alvo_em_pasta(
            t("toca.cacar.escolher_md_limpar"),
            TEXTOS_POR_LIMPAR_PADRAO,
            (".md",),
            t("toca.sel_md.todos"),
            t("toca.cacar.md_manual"),
        )
        if not alvo:
            return
        if Path(alvo).suffix.lower() == ".md":
            args = [PYTHON, script("limpar.py"), alvo]
        else:
            args = [PYTHON, script("limpar.py"), "--pasta", alvo]
        args.append("--diagnosticar")
        rodar(args)
        return

    if escolha == "3":
        alvo = selecionar_alvo_em_pasta(
            t("toca.cacar.escolher_md_cat"),
            TEXTOS_POR_LIMPAR_PADRAO,
            (".md",),
            t("toca.sel_md.todos"),
            t("toca.cacar.md_manual"),
        )
        if not alvo:
            return
        args = [PYTHON, script("catalogar.py"), alvo, "--aplicar"]
        adicionar_flag(args, t("toca.cacar.recursivo"), "--recursivo")
        adicionar_flag(args, t("toca.cacar.forcar_meta"), "--forcar")
        limite = perguntar(t("toca.cacar.limite_arquivos"))
        if limite:
            args.extend(["--limite", limite])
        rodar(args)
        return

    entrada = selecionar_alvo_em_pasta(
        t("toca.cacar.escolher_pdf"),
        PDFS_PADRAO,
        (".pdf",),
        t("toca.cacar.todos_pdfs"),
        t("toca.cacar.pdf_manual"),
        recursivo=True,
    )
    if not entrada:
        return
    saida = perguntar(t("toca.cacar.pasta_saida_md"), TEXTOS_POR_LIMPAR_PADRAO)
    converter = [PYTHON, script("converter.py"), entrada, "--saida", saida]
    adicionar_opcoes_docling(converter)
    adicionar_flag(converter, t("toca.cacar.forcar_reconv"), "--forcar")
    adicionar_flag(converter, t("toca.cacar.ocr"), "--com-ocr")
    codigo_conversao = rodar(converter)
    if codigo_conversao == 0:
        alvo_limpeza = markdown_convertido_para(entrada, saida)
        console.print(f"\n[dim]{t('toca.cacar.md_alvo', alvo=alvo_limpeza)}[/dim]")
        if Path(alvo_limpeza).suffix.lower() == ".md":
            limpar = [PYTHON, script("limpar.py"), alvo_limpeza]
        else:
            limpar = [PYTHON, script("limpar.py"), "--pasta", alvo_limpeza]
        limpar.extend(["--in-place", "--catalogar"])
        rodar(limpar)
    else:
        console.print(f"\n[red]{t('toca.cacar.erro_conv')}[/red]")


def comparar_terra(original: Optional[Path], relacional: bool) -> None:
    """Reutiliza leituras locais sem executar novamente o modelo de leitura."""
    from datetime import datetime
    from documentos_rato import extrair_frontmatter
    from registros_roer import RegistrosRoer

    pasta = str(original.parent) if original else TEXTOS_PADRAO
    arquivo = original.name if original else selecionar_arquivo_markdown(pasta)
    if not arquivo:
        return
    fonte = caminho_no_projeto(pasta) / arquivo
    versoes = {}
    if not fonte.is_file():
        console.print(t("toca.roer.terra_ausente"))
        return
    raiz = PROJECT_ROOT / ".rato/comparacoes"
    modelos = {}
    origens = {"biblioteca": PROJECT_ROOT / "fichas"}
    origens.update({v.name: v for v in sorted(raiz.glob("*"), reverse=True)
                    if re.fullmatch(r"\d{8}-\d{6}-\d{6}", v.name)})
    for chave, versao in origens.items():
        if versao.is_symlink():
            continue
        bruta = versao / "leituras-brutas" / f"LEITURA_{fonte.stem}.md"
        if not bruta.is_file() or bruta.is_symlink():
            continue
        meta, _ = extrair_frontmatter(bruta.read_text(encoding="utf-8"))
        registros = RegistrosRoer(versao / "geracoes-canonicas", fonte)
        perfil = (meta.get("provedor-leitura"), meta.get("modelo-leitura"))
        if (perfil in (("openai", MODELO_TERRA), ("ollama", MODELO_OLLAMA_PADRAO))
                and meta.get("fonte-conteudo-sha256") == registros.fonte["sha256"]
                and registros.pasta.is_dir() and any(registros.pasta.glob("*.json"))):
            modelos[chave] = perfil
            nome = t("toca.roer.biblioteca") if chave == "biblioteca" else chave
            versoes[chave] = f"{nome} · {meta.get('chunks-processados')} · {perfil[1]}"
    if not versoes:
        console.print(t("toca.roer.terra_ausente"))
        return
    versao = escolher_numerado(t("toca.roer.terra_origem"), {**versoes, "voltar": t("toca.voltar")}, next(iter(versoes)))
    if versao == "voltar":
        return
    destino = Path(".rato/comparacoes") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    args = compor_comando_roer(
        PYTHON, modo="completo", pasta=pasta, arquivo=arquivo,
        saida=str(destino / "fichas-finais"), leituras=str(destino / "leituras-brutas"),
        provedor_leitura=modelos[versao][0], modelo_leitura=modelos[versao][1],
        provedor_ficha="openai", modelo_ficha=MODELO_TERRA, explicitar_provedor_leitura=True)
    args.extend(["--comparar", "--sintese-imanente", "--somente-cache-leituras",
                 "--reusar-comparacao", versao])
    if relacional:
        args.extend(["--relacional", "--provedor-relacional", "openai"])
    pergunta = "toca.roer.terra_completo" if relacional else "toca.roer.terra_imanente"
    if confirmar(t(pergunta, arquivo=arquivo, versao=versoes[versao], destino=str(destino)), padrao=False):
        rodar(args, confirmar_antes=False)


def menu_roer(original: Optional[Path] = None) -> None:
    cabecalho("ROER")
    modo = "completo" if original else escolher_por_inicial(
        t("toca.roer.modo"),
        {
            "completo": t("toca.roer.modo.completo"),
            "imanente": t("toca.roer.modo.imanente"),
            "relacional": t("toca.roer.modo.relacional"),
            "retomar": t("toca.roer.modo.retomar"),
            "voltar": t("toca.voltar"),
        },
        "completo", atalhos={"retomar": "t"},
    )
    if modo == "voltar":
        return
    escolha = modo
    modo = "completo"
    retomada = escolha == "retomar"
    if escolha == "relacional":
        perfil = "ollama"
        if confirmar(t("toca.roer.relacional_openai"), padrao=False):
            perfil = "openai"
    else:
        perfil = escolher_numerado(
            t("toca.roer.perfil"),
            {
                "openai": t("toca.roer.perfil.openai"),
                "ollama": t("toca.roer.perfil.ollama"),
                "hibrido": t("toca.roer.perfil.hibrido"),
                **({"terra": t("toca.roer.perfil.terra")} if not retomada else {}),
            },
            "openai",
        )
    if perfil == "terra":
        comparar_terra(original, escolha == "completo")
        return
    if original:
        pasta, arquivo = str(original.parent), original.name
        saida, leituras = "fichas/fichas-finais", "fichas/leituras-brutas"
    else:
        pasta = perguntar(t("toca.roer.pasta_md"), TEXTOS_PADRAO)
        saida = perguntar(t("toca.roer.pasta_fichas"), "fichas/fichas-finais")
        leituras = perguntar(t("toca.roer.pasta_leituras"), "fichas/leituras-brutas")

    if perfil == "hibrido":
        provedor_leitura = escolher_numerado(
            t("toca.roer.prov_leitura"),
            {"ollama": t("toca.roer.prov.ollama"), "openai": t("toca.roer.prov.openai")},
            "ollama",
        )
    else:
        provedor_leitura = "openai" if perfil == "openai" else "ollama"
    if escolha == "relacional":
        modelo_leitura = MODELO_OLLAMA_PADRAO
    elif provedor_leitura == "openai":
        modelo_leitura = perguntar(t("toca.roer.mod_leitura_openai"), MODELO_TERRA)
    else:
        modelo_leitura = perguntar(t("toca.roer.mod_leitura_ollama"), MODELO_OLLAMA_PADRAO)

    if perfil == "hibrido":
        provedor_ficha = escolher_numerado(
            t("toca.roer.prov_ficha"),
            {"ollama": t("toca.roer.prov.ollama"), "openai": t("toca.roer.prov.openai")},
            "ollama",
        )
    else:
        provedor_ficha = "openai" if perfil == "openai" else "ollama"
    if provedor_ficha == "openai":
        modelo_ficha = perguntar(t("toca.roer.mod_ficha_openai"), MODELO_TERRA)
    else:
        modelo_ficha = perguntar(t("toca.roer.mod_ficha_ollama"), MODELO_OLLAMA_PADRAO) or None

    if not original:
        arquivo = selecionar_arquivo_markdown(pasta)
    if arquivo is None:
        return
    if not arquivo and escolha != "imanente":
        console.print(t("toca.roer.retomar_unico"))
        return
    comparar = False
    if arquivo and escolha in {"completo", "imanente"}:
        from documentos_rato import extrair_frontmatter
        from datetime import datetime
        antigos = (caminho_no_projeto(leituras) / f"LEITURA_{Path(arquivo).stem}.md",
                   caminho_no_projeto(saida) / f"FICHA_{Path(arquivo).stem}.md")
        if any(p.is_file() and not extrair_frontmatter(p.read_text(encoding="utf-8"))[0].get("fonte-sha256")
               for p in antigos):
            pasta_nova = Path(".rato/comparacoes") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            if not confirmar(t("toca.roer.comparar", pasta=str(pasta_nova)), padrao=False):
                return
            comparar = True
            leituras = str(pasta_nova / "leituras-brutas")
            saida = str(pasta_nova / "fichas-finais")
    rodada_retomada = None
    if retomada:
        etapas = {
            "leitura": t("toca.roer.modo.fichar"),
            "ficha": t("toca.roer.retomar_ficha"),
        }
        if provedor_ficha == "openai" and modelo_ficha:
            etapas.update({"2": t("toca.roer.retomar_r2"), "3": t("toca.roer.retomar_r3")})
        rodada_retomada = escolher_numerado(t("toca.roer.retomar_de"), etapas, "leitura")
        if rodada_retomada == "leitura":
            modo = "fichar"
            rodada_retomada = None

    args = compor_comando_roer(
        PYTHON,
        modo=modo,
        pasta=pasta,
        saida=saida,
        leituras=leituras,
        provedor_leitura=provedor_leitura,
        modelo_leitura=modelo_leitura,
        provedor_ficha=provedor_ficha,
        modelo_ficha=modelo_ficha,
        explicitar_provedor_leitura=(perfil == "hibrido"),
        retomada=retomada,
        rodada_retomada=rodada_retomada,
        arquivo=arquivo,
    )
    if not arquivo:
        adicionar_flag(args, t("toca.roer.subpastas"), "--recursivo")
        integridade = escolher_numerado(
            t("toca.roer.filtro_int"),
            {
                "bons": t("toca.roer.filtro_bons"),
                "bons-ressalvas": t("toca.roer.filtro_ressalvas"),
                "todos": t("toca.roer.filtro_todos"),
            },
            "bons",
        )
        if integridade == "bons":
            args.extend(["--integridade", "bom-para-roer"])
        elif integridade == "bons-ressalvas":
            args.extend(["--integridade", "bom-para-roer", "aceitavel-com-ressalvas"])
    if not original:
        limite = perguntar(t("toca.cacar.limite_arquivos"))
        if limite:
            args.extend(["--limite", limite])
        adicionar_flag(args, t("toca.roer.dry_run"), "--dry-run", padrao=True)
    if escolha == "relacional":
        args.extend(["--somente-relacional", "--provedor-relacional", perfil])
    elif escolha == "completo":
        args.append("--relacional")
        if provedor_ficha == "openai" and "--dry-run" not in args:
            if confirmar(t("toca.roer.relacional_openai"), padrao=False):
                args.extend(["--provedor-relacional", "openai"])
    if escolha != "relacional":
        args.append("--sintese-imanente")
    if comparar:
        args.append("--comparar")
    elif escolha != "relacional":
        adicionar_flag(args, t("toca.roer.forcar"), "--forcar")
    diagnosticos_antes = diagnosticos_roer(pasta, leituras, arquivo) if arquivo else set()
    codigo = rodar(args)
    if (codigo == 1 and arquivo and escolha != "relacional" and modo == "completo" and "--dry-run" not in args):
        falha = falha_recente_limite_roer(pasta, leituras, arquivo, diagnosticos_antes)
        if falha and ((falha[0].startswith("leitura_") and provedor_leitura == "openai")
                      or (not falha[0].startswith("leitura_") and provedor_ficha == "openai")):
            etapa, limite = falha
            sugestao = min(32000, max(16000, limite * 2))
            if sugestao > limite:
                novo = perguntar(t("toca.roer.novo_teto", etapa=etapa, atual=limite), str(sugestao))
                if novo.isdecimal() and limite < int(novo) <= 32000:
                    novo_limite = int(novo)
                    if confirmar(t("toca.roer.confirmar_retentativa", etapa=etapa, novo=novo_limite)):
                        tentativa = remover_retomada_anterior(args) + ["--retomar-etapa-openai", etapa,
                                     "--orcamento-retomada-openai", str(novo_limite)]
                        codigo = rodar(tentativa, confirmar_antes=False)
                else:
                    console.print(t("toca.roer.teto_invalido", atual=limite))
    if codigo == 1:
        console.print(f"[yellow]{t('toca.roer.codigo1')}[/yellow]")
    elif codigo == 2:
        console.print(f"[red]{t('toca.roer.codigo2')}[/red]")
    elif codigo not in (None, 0):
        console.print(f"[red]{t('toca.roer.interrompido', codigo=codigo)}[/red]")


def diagnosticos_roer(pasta: str, leituras: str, arquivo: str) -> set[Path]:
    fonte = caminho_no_projeto(pasta) / arquivo
    if not fonte.is_file():
        return set()
    from registros_roer import RegistrosRoer

    registros = RegistrosRoer(caminho_no_projeto(leituras).parent / "geracoes-canonicas", fonte)
    legada = registros.raiz_fonte / hashlib.sha256(fonte.read_bytes()).hexdigest()
    return {diagnostico for pasta_cache in (registros.pasta, legada)
            for diagnostico in (pasta_cache / "diagnosticos").glob("*.json")}


def remover_retomada_anterior(args: list[str]) -> list[str]:
    resultado = []
    i = 0
    while i < len(args):
        if args[i] == "--retomar-apenas-ficha-final":
            i += 1
        elif args[i] == "--retomar-condensacao-openai-na-rodada":
            i += 2
        else:
            resultado.append(args[i])
            i += 1
    return resultado


def falha_recente_limite_roer(pasta: str, leituras: str, arquivo: str,
                             anteriores: set[Path]) -> tuple[str, int] | None:
    novos = diagnosticos_roer(pasta, leituras, arquivo) - anteriores
    for caminho in sorted(novos, key=lambda p: p.stat().st_mtime_ns, reverse=True):
        try:
            registro = json.loads(caminho.read_text(encoding="utf-8"))
            identidade = registro["identidade"]
            etapa = identidade["etapa"]
            limite = identidade["inferência"]["requisicao"]["max_output_tokens"]
            if ("incomplete: max_output_tokens" in registro["erro"]
                    and identidade["inferência"]["provedor"] == "openai"
                    and re.fullmatch(r"leitura_\d{4}|condensacao_r\d+_g\d+|ficha_final", etapa)
                    and isinstance(limite, int) and limite > 0):
                return etapa, limite
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def menu_farejar() -> None:
    cabecalho("FAREJAR")
    escolha = escolher(
        t("toca.farejar.acao"),
        {
            "1": t("toca.farejar.op1"),
            "2": t("toca.farejar.op2"),
            "3": t("toca.farejar.op3"),
            "4": t("toca.farejar.op4"),
            "5": t("toca.farejar.op5"),
            "6": t("toca.farejar.op6"),
            "7": t("toca.farejar.op7"),
            "0": t("toca.voltar"),
        },
        "7",
    )
    if escolha == "7":
        rodar([PYTHON, script("leitor_farejar.py")], confirmar_antes=False)
        return
    if escolha == "0":
        return
    if escolha == "1":
        args = [
            PYTHON,
            script("farejar.py"),
            "indexar",
            "--pasta",
            perguntar(t("toca.farejar.pasta_md"), TEXTOS_PADRAO),
        ]
        console.print(f"[dim]{t('toca.farejar.aviso_indexar')}[/dim]\n")
    elif escolha == "2":
        consulta = perguntar(t("toca.farejar.consulta"))
        if not consulta:
            return
        busca = escolher(
            t("toca.farejar.tipo_busca"),
            {
                "conceitual": t("toca.farejar.busca.conceitual"),
                "palavras": t("toca.farejar.busca.palavras"),
                "hibrida": t("toca.farejar.busca.hibrida"),
            },
            "hibrida",
        )
        perfil = "ollama"
        modelo_embedding = perguntar(t("toca.roer.modelo_emb"), modelo_embedding_padrao(perfil))
        args = compor_comando_farejar_buscar(
            PYTHON,
            consulta=consulta,
            busca=busca,
            modelo_embedding=modelo_embedding,
            provedor_embedding=perfil,
        )
    elif escolha == "3":
        consulta = perguntar(t("toca.farejar.consulta"))
        if not consulta:
            return
        busca = escolher(
            t("toca.farejar.tipo_busca"),
            {
                "conceitual": t("toca.farejar.busca.conceitual"),
                "palavras": t("toca.farejar.busca.palavras"),
                "hibrida": t("toca.farejar.busca.hibrida"),
            },
            "hibrida",
        )
        perfil = escolher_numerado(
            t("toca.roer.perfil"),
            {
                "hibrido": t("toca.farejar.perfil_hibrido"),
                "openai": t("toca.roer.perfil.openai"),
                "ollama": t("toca.roer.perfil.ollama"),
                "manual": t("toca.farejar.perfil_manual"),
            },
            "hibrido",
        )
        if perfil in {"hibrido", "openai", "ollama"}:
            provedor_embedding, provedor_chat, provedor_relacoes = resolver_provedores_farejar(perfil)
            provedor_embedding = "ollama"
        else:
            provedor_embedding = "ollama"
            provedor_chat = escolher_numerado(t("toca.farejar.prov_chat"), {"openai": "OpenAI", "ollama": "Ollama"}, "openai")
            provedor_relacoes = escolher_numerado(t("toca.farejar.prov_relacoes"), {"openai": "OpenAI", "ollama": "Ollama"}, "openai")
        modelo_embedding = perguntar(t("toca.roer.modelo_emb"), modelo_embedding_padrao(provedor_embedding))
        modelo_chat = perguntar(t("toca.farejar.mod_chat"), modelo_padrao_etapa("farejar", provedor_chat))
        modelo_relacoes = perguntar(t("toca.farejar.mod_relacoes"), modelo_padrao_etapa("farejar", provedor_relacoes))
        pasta_saida = perguntar(t("toca.farejar.pasta_conceitos"), "fichas/conceitos")
        args = compor_comando_farejar_conceituar(
            PYTHON,
            consulta=consulta,
            busca=busca,
            modelo_embedding=modelo_embedding,
            provedor_embedding=provedor_embedding,
            provedor_chat=provedor_chat,
            modelo_chat=modelo_chat,
            provedor_relacoes=provedor_relacoes,
            modelo_relacoes=modelo_relacoes,
            pasta_saida=pasta_saida,
        )
    elif escolha == "4":
        modo = escolher(
            t("toca.farejar.atualizacao"),
            {
                "todos": t("toca.farejar.at_todos"),
                "alguns": t("toca.farejar.at_alguns"),
                "listar": t("toca.farejar.at_listar"),
            },
            "listar",
        )
        args = [PYTHON, script("farejar.py"), "atualizar-conceitos"]
        if modo == "listar":
            args.append("--listar")
        else:
            if modo == "alguns":
                conceitos = perguntar(t("toca.farejar.conceitos_pv"))
                if not conceitos:
                    return
                args.extend([item.strip() for item in conceitos.split(";") if item.strip()])
            busca = escolher(
                t("toca.farejar.tipo_busca"),
                {
                    "conceitual": t("toca.farejar.busca.conceitual"),
                    "palavras": t("toca.farejar.busca.palavras"),
                    "hibrida": t("toca.farejar.busca.hibrida"),
                },
                "hibrida",
            )
            emb, chat, relacoes = resolver_provedores_farejar("hibrido")
            args.extend(opcoes_farejar_conceitos(
                busca=busca, provedor_embedding=emb, provedor_chat=chat, provedor_relacoes=relacoes,
                modelo_embedding=perguntar(t("toca.roer.modelo_emb"), modelo_embedding_padrao(emb)),
                modelo_chat=perguntar(t("toca.farejar.mod_chat"), modelo_padrao_etapa("farejar", chat)),
                modelo_relacoes=perguntar(t("toca.farejar.mod_relacoes"), modelo_padrao_etapa("farejar", relacoes)),
            ))
    elif escolha == "5":
        texto = perguntar(t("toca.farejar.aprendizado"))
        if not texto:
            return
        args = [PYTHON, script("farejar.py"), "aprender", texto]
        tags = perguntar(t("toca.farejar.tags"))
        if tags:
            args.extend(["--tags", *tags.split()])
    else:
        args = [PYTHON, script("farejar.py"), "aprendizados"]
    if escolha in {"2", "3"} or (escolha == "4" and modo != "listar"):
        escala = escolher(
            t("toca.farejar.escala"),
            {"passagens": t("toca.farejar.passagens"), "documentos": t("toca.farejar.documentos")},
            "passagens",
        )
        args.extend(["--escala", escala])
    rodar(args, confirmar_antes=escolha != "6")


def menu_digerir() -> None:
    from percurso import iniciar_atualizacoes
    iniciar_atualizacoes()
    cabecalho("DIGERIR")
    modo = escolher(
        t("toca.roer.modo"),
        {
            "1": t("toca.digerir.op1"),
            "2": t("toca.digerir.percurso"),
            "3": t("toca.digerir.temporal"),
            "0": t("toca.voltar"),
        },
        "1",
    )
    if modo == "3":
        from toca_percurso import digerir_questao
        digerir_questao(sys.modules[__name__])
        return
    if modo == "2":
        from toca_percurso import navegar
        navegar(sys.modules[__name__])
        return
    if modo == "0":
        return

    provedor = escolher_numerado(
        t("toca.digerir.provedor"),
        {"openai": t("toca.roer.perfil.openai"), "ollama": t("toca.roer.perfil.ollama")},
        "openai",
    )
    modelo = perguntar(
        t("toca.digerir.mod_openai") if provedor == "openai" else t("toca.digerir.mod_ollama"),
        modelo_padrao_etapa("digerir", provedor),
    )
    args = compor_comando_digerir(PYTHON, provedor=provedor, modelo=modelo)

    fonte = escolher(
        t("toca.digerir.fonte"),
        {
            "1": t("toca.digerir.fonte_chunks"),
            "2": t("toca.digerir.fonte_arquivos"),
            "0": t("toca.voltar"),
        },
        "1",
    )
    if fonte == "0":
        return
    if fonte == "1":
        args.extend(["--dias", perguntar(t("toca.digerir.dias"), "30")])
    else:
        arquivos = perguntar(t("toca.digerir.arquivos_md"))
        if not arquivos:
            return
        args.extend(["--arquivos", *shlex.split(arquivos)])
    adicionar_flag(args, t("toca.digerir.salvar_dig"), "--salvar", True)
    rodar(args)


def menu_toca() -> None:
    cabecalho("TOCA")
    tabela = Table(title=t("toca.estado.titulo"), show_header=True)
    tabela.add_column(t("toca.estado.col_item"))
    tabela.add_column(t("toca.estado.col_caminho"))
    tabela.add_column(t("toca.estado.col_existe"))
    for caminho in [
        PDFS_PADRAO,
        TEXTOS_PADRAO,
        "fichas",
        "fichas/fichas-finais",
        "fichas/escavacoes",
        "fichas/leituras-brutas",
        "fichas/relacoes",
        ".embeddings",
        "rato/biblioteca_referencias.sqlite",
    ]:
        existe = t("comum.sim") if (PROJECT_ROOT / caminho).exists() else t("comum.nao")
        tabela.add_row(caminho, str(PROJECT_ROOT / caminho), existe)
    console.print(tabela)
    console.print(f"\n[dim]{t('toca.estado.raiz', raiz=PROJECT_ROOT)}[/dim]")
    pausar()


def menu_idioma() -> None:
    cabecalho(t("toca.menu.idioma.titulo"))
    novo = escolher(
        t("toca.idioma.selecionar"),
        {"en": t("toca.idioma.en"), "pt": t("toca.idioma.pt")},
        obter_idioma(),
    )
    definir_idioma(novo)
    console.print(f"\n[green]{t('toca.idioma.alterado')}[/green]")
    pausar()


def indexar_original_toca() -> None:
    originais = [p.relative_to(PROJECT_ROOT) for p in arquivos_markdown(TEXTOS_PADRAO)
                 if descoberta_permitida(p.relative_to(PROJECT_ROOT))
                 and ficheiro_regular(PROJECT_ROOT, str(p.relative_to(PROJECT_ROOT)))]
    if not originais:
        console.print(t("toca.sel_md.sem_arquivos"))
        pausar()
        return
    indice = selecionar_com_setas(t("toca.arrumar.selecionar"), [p.name for p in originais])
    if indice == -1:
        for numero, rel in enumerate(originais, 1):
            console.print(f"{numero}  {rel.name}", markup=False)
        valor = perguntar(t("toca.arrumar.numero"))
        if not valor.isdecimal() or not 1 <= int(valor) <= len(originais):
            return
        indice = int(valor) - 1
    if indice is None:
        return
    original = originais[indice]
    if not confirmar(t("toca.arrumar.confirmar_original", arquivo=original.name)):
        return
    args = [PYTHON, script("arrumar.py"), "indexar-original", "--documento", str(original), "--executar"]
    if rodar(args, confirmar_antes=False, pausar_sucesso=False) != 0:
        return
    if confirmar(t("toca.arrumar.roer_agora", arquivo=original.name), padrao=True):
        menu_roer(original)


def menu_arrumar() -> None:
    """Entrada própria do Arrumar; inferências exigem escolha e confirmação."""
    cabecalho("ARRUMAR")
    opcoes = {
        "i": t("toca.arrumar.indexar"),
        "e": t("toca.arrumar.estrutura"),
        "1": t("toca.arrumar.op1"),
        "2": t("toca.arrumar.op2"),
        "3": t("toca.arrumar.op3"),
        "4": t("toca.arrumar.op4"),
        "7": t("toca.arrumar.op7"),
        "0": t("toca.arrumar.voltar"),
    }
    escolha = escolher(t("toca.arrumar.acao"), opcoes, "i")
    if escolha == "e":
        arquivo = selecionar_arquivo_markdown(TEXTOS_PADRAO, titulo=t("toca.arrumar.estrutura"))
        if arquivo is None:
            return
        args = [PYTHON, script("arrumar.py"), "estrutura"]
        if arquivo:
            args += ["--documento", str(Path(TEXTOS_PADRAO) / arquivo)]
        if confirmar(t("toca.arrumar.gravar_estrutura", alvo=arquivo or t("toca.sel_md.todos")), padrao=False):
            args.append("--executar")
        rodar(args)
        return
    if escolha == "i":
        indexar_original_toca()
        return
    if escolha == "0":
        return
    raiz = perguntar(t("toca.arrumar.raiz"), str(PROJECT_ROOT))
    db = perguntar(t("toca.arrumar.db"), "rato/biblioteca_referencias.sqlite")
    if escolha == "7":
        revisar_invalidacoes(Path(raiz), Path(db))
        return
    modos = {"1": "diagnosticar", "2": "texto", "3": "diagnosticar-vetores",
             "4": "vetorizar-local"}
    args = [PYTHON, script("arrumar.py"), modos[escolha], "--raiz", raiz, "--db", db]
    if escolha in {"3", "4"}:
        documento = perguntar(t("toca.arrumar.documento"))
        if not documento:
            return
        limite = perguntar(t("toca.arrumar.limite"), "512")
        args += ["--documento", documento, "--limite", limite]
        armazenamento = perguntar(t("toca.arrumar.armazenamento"), str(EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO))
        args += ["--armazenamento", armazenamento]
    if escolha == "4":
        args.append("--executar")
    rodar(args)


def revisar_invalidacoes(raiz: Path, db: Path) -> None:
    """Revisão humana do plano P6; confirmação ligada à lista material exibida."""
    from identidade_documental.invalidacao import (pendencias_para_revisao, diagnosticar,
        descobrir_jsonl, preparar_invalidacao, executar_invalidacao)
    from identidade_documental.registro import Registro
    raiz = raiz.resolve()
    db = db if db.is_absolute() else raiz / db
    pendencias = pendencias_para_revisao(raiz)
    if not pendencias:
        console.print(t("toca.arrumar.sem_pendencias"))
        return
    for i, item in enumerate(pendencias, 1):
        console.print(f"({i}) {item['caminho']} · {item['relacionados']} relacionado(s)")
    escolha = perguntar(t("toca.arrumar.selecionar_pendencia"))
    if not escolha.isdecimal() or not 1 <= int(escolha) <= len(pendencias):
        return
    selecionada = pendencias[int(escolha) - 1]
    reg = Registro.carregar(raiz / "proveniencia/identidades/registro.jsonl")
    fonte = next(d for d in reg if d["doc_uid"] == selecionada["doc_uid"])
    estados = [e for e in fonte["estados"] if e.get("sha256_corpo")]
    for i, estado in enumerate(estados, 1):
        console.print(f"({i}) {estado.get('desde', 'data ausente')}")
    versao = perguntar(t("toca.arrumar.selecionar_versao"), str(len(estados)))
    if not versao.isdecimal() or not 1 <= int(versao) <= len(estados):
        return
    estado_sha = estados[int(versao) - 1]["sha256_corpo"]
    jsonl = descobrir_jsonl(raiz)
    diagnostico = diagnosticar(raiz, Path(selecionada["caminho"]), estado_sha,
                              db=db, jsonl=jsonl)
    console.print(t("toca.arrumar.confirmados"))
    for item in diagnostico["confirmados"]:
        console.print(f"  {item.get('natureza')}: {item.get('caminho')}")
    ambiguos = [x for x in diagnostico["ambiguos"] if x.get("caminho") and
                x.get("natureza") in ("leitura", "ficha")]
    console.print(t("toca.arrumar.ambiguos"))
    for i, item in enumerate(ambiguos, 1):
        console.print(f"({i}) {item.get('natureza')}: {item['caminho']} · {item.get('motivo', '')}")
    selecao = perguntar(t("toca.arrumar.selecionar_legados"))
    numeros = [int(x) for x in selecao.replace(",", " ").split() if x.isdecimal()]
    if len(numeros) != len(set(numeros)) or any(not 1 <= n <= len(ambiguos) for n in numeros):
        console.print(t("toca.arrumar.selecao_invalida"))
        return
    legados = tuple(ambiguos[n - 1]["caminho"] for n in numeros)
    ambiguos_jsonl = sorted({Path(x["arquivo"]) for x in diagnostico["jsonl"]
                            if x["nivel"] == "ambigua"})
    for i, arquivo in enumerate(ambiguos_jsonl, 1):
        console.print(f"({i}) JSONL ambíguo: {arquivo}")
    selecao_jsonl = perguntar(t("toca.arrumar.selecionar_jsonl"))
    numeros_jsonl = [int(x) for x in selecao_jsonl.replace(",", " ").split() if x.isdecimal()]
    if len(numeros_jsonl) != len(set(numeros_jsonl)) or any(
        not 1 <= n <= len(ambiguos_jsonl) for n in numeros_jsonl
    ):
        console.print(t("toca.arrumar.selecao_invalida"))
        return
    jsonl_legados = tuple(ambiguos_jsonl[n - 1] for n in numeros_jsonl)
    lista = preparar_invalidacao(raiz, Path(selecionada["caminho"]), estado_sha, db,
                                jsonl=jsonl, legados=legados,
                                jsonl_legados=jsonl_legados)
    console.print(t("toca.arrumar.lista_exata"))
    for item in lista["produtos"]:
        console.print(f"  arquivo: {item['caminho']} ({item['nivel']})")
    for item in lista["jsonl"]:
        console.print(f"  vetor: {item['caminho']} ({item['nivel']})")
    for item in lista["sqlite_fts"]:
        console.print(f"  SQLite/FTS: {item['caminho']}")
    console.print(f"  {len(lista['ambiguos_nao_selecionados'])} relação(ões) ambígua(s) preservada(s)")
    if not (lista["produtos"] or lista["jsonl"] or lista["sqlite_fts"]):
        return
    if perguntar(t("toca.arrumar.confirmacao_eliminar")) != "ELIMINAR":
        return
    resultado = executar_invalidacao(raiz, Path(selecionada["caminho"]), estado_sha, db,
                                    lista["autorizacao_sha256"], jsonl=jsonl, legados=legados,
                                    jsonl_legados=jsonl_legados)
    console.print(json.dumps(resultado, ensure_ascii=False, indent=2))


def _menu_principal():
    """Ordem, atalhos e ações compartilhados pelas interfaces Textual e Rich."""
    return {
        "1": (t("toca.menu.cacar.titulo"), t("toca.menu.cacar.desc"), menu_cacar),
        "2": ("ARRUMAR", t("toca.menu.arrumar.desc"), menu_arrumar),
        "3": ("ROER", t("toca.menu.roer.desc"), menu_roer),
        "4": ("FAREJAR", t("toca.menu.farejar.desc"), menu_farejar),
        "5": ("DIGERIR", t("toca.menu.digerir.desc"), menu_digerir),
        "6": ("TOCA", t("toca.menu.toca.desc"), menu_toca),
        "7": (t("toca.menu.idioma.titulo"), t("toca.menu.idioma.desc", atual=obter_idioma().upper()), menu_idioma),
        "0": (t("toca.menu.sair"), "", None),
    }


def _itens_menu_principal() -> list[dict]:
    return [{"valor": n, "etiqueta": f"{n}  {nome}" + (f" · {desc}" if desc else ""), "atalho": n}
            for n, (nome, desc, _) in _menu_principal().items()]


def renderizar_menu_principal() -> Table:
    tabela = Table(show_header=False, box=None)
    for n, (nome, desc, acao) in _menu_principal().items():
        tabela.add_row(f"[{n}]", f"[bold]{nome}[/bold]" if acao else nome, desc)
    return tabela


def menu() -> None:
    while True:
        ui.definir_secao(None)
        escolha = None
        if ui.ativa():
            escolha = _escolher_tui(
                t("toca.menu.escolher_opcao"), _itens_menu_principal(), "1", {"0": ""},
                arte=RATO_ASCII)
        if escolha is None:
            cabecalho()
            console.print(renderizar_menu_principal())
            escolha = perguntar(t("toca.menu.escolher_opcao"))
        if escolha == "0":
            console.print(f"\n[green]{t('toca.despedida')}[/green]")
            break
        opcoes = _menu_principal()
        if escolha in opcoes:
            opcoes[escolha][2]()
        else:
            console.print(f"[red]{t('comum.opcao_desconhecida')}[/red]")
            pausar()


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--idioma", choices=("en", "pt"), default=None)
    args, _ = parser.parse_known_args(argv)
    if args.idioma:
        definir_idioma(args.idioma)
    menu()


if __name__ == "__main__":
    main()
