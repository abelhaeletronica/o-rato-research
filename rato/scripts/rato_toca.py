"""
O Rato: biblioteca · rastros · toca

Menu interativo para os scripts operacionais em rato/scripts.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Optional

from config_rato import (
    PDFS_PADRAO as _PDFS_PADRAO_PATH,
    REPO_ROOT as PROJECT_ROOT,
    SCRIPT_DIR,
    TEXTOS_ENTRADA_PADRAO as _TEXTOS_ENTRADA_PADRAO_PATH,
)
from i18n_rato import definir_idioma, obter_idioma, t
from orcamentos_roer import (
    MODELO_OLLAMA_PADRAO,
    MODELO_TERRA,
)
from perfis_rato import (
    compor_comando_digerir,
    compor_comando_escavar,
    compor_comando_farejar_buscar,
    compor_comando_farejar_conceituar,
    compor_comando_roer,
    compor_comandos_farejar_busca_dupla,
    modelo_embedding_padrao,
    modelo_padrao_etapa,
    resolver_provedores_farejar,
)

from rich.console import Console
from rich.panel import Panel
from rich.table import Table


console = Console()

PYTHON = sys.executable or "python3"
TEXTOS_PADRAO = str(_TEXTOS_ENTRADA_PADRAO_PATH)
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
    console.clear()
    console.print(f"[green]{RATO_ASCII}[/green]")
    subtitulo = t("toca.subtitulo")
    if titulo:
        subtitulo = f"{subtitulo}\n[bold]{titulo}[/bold]"
    console.print(Panel.fit("[bold]O RATO[/bold]\n" + subtitulo, border_style="green"))


def pausar() -> None:
    console.input(f"\n[green]{t('comum.pausar')}[/green]")


def perguntar(texto: str, padrao: Optional[str] = None) -> str:
    sufixo = f" [dim]({padrao})[/dim]" if padrao is not None else ""
    valor = console.input(f"[green]{texto}[/green]{sufixo}: ").strip()
    return valor or (padrao or "")


def confirmar(texto: str, padrao: bool = False) -> bool:
    opcoes = "S/n" if padrao else "s/N"
    resposta = console.input(f"[yellow]{texto}[/yellow] [{opcoes}] ").strip().lower()
    if not resposta:
        return padrao
    return resposta in {"s", "sim", "y", "yes"}


def escolher(texto: str, opcoes: dict[str, str], padrao: str) -> str:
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


def escolher_por_inicial(texto: str, opcoes: dict[str, str], padrao: str) -> str:
    iniciais: dict[str, str] = {}
    for chave in opcoes:
        inicial = chave[0].lower()
        if inicial in iniciais:
            raise ValueError(f"Inicial repetida nas opções: {inicial}")
        iniciais[inicial] = chave

    console.print(f"\n[bold]{texto}[/bold]")
    for chave, descricao in opcoes.items():
        inicial = chave[0].lower()
        marca = f" [dim]({t('comum.padrao')})[/dim]" if chave == padrao else ""
        console.print(f"  ({inicial}) {chave} - {descricao}{marca}")

    padrao_inicial = padrao[0].lower()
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


def rodar(args: list[str], *, confirmar_antes: bool = True) -> Optional[int]:
    console.print("\n[bold green]$ " + formatar_comando(args) + "[/bold green]\n")
    if confirmar_antes and not confirmar(t("comum.executar_comando")):
        console.print(f"[dim]{t('comum.comando_cancelado')}[/dim]")
        pausar()
        return None
    resultado = subprocess.run(args, cwd=PROJECT_ROOT, env=ambiente_subprocesso())
    pausar()
    return resultado.returncode


def rodar_buscas_conceituais_separadas(comandos: list[tuple[str, list[str]]]) -> list[int]:
    """Executa buscas independentes; nunca combina ou compara seus resultados."""
    console.print(f"\n[bold green]{t('toca.busca_dupla.aviso')}[/bold green]")
    if not confirmar(t("toca.busca_dupla.confirmar")):
        console.print(f"[dim]{t('toca.busca_dupla.cancelada')}[/dim]")
        pausar()
        return []

    retornos = []
    for rotulo, args in comandos:
        console.print(f"\n[bold cyan]== {rotulo} ==[/bold cyan]")
        console.print("[bold green]$ " + formatar_comando(args) + "[/bold green]\n")
        try:
            resultado = subprocess.run(args, cwd=PROJECT_ROOT, env=ambiente_subprocesso())
            retornos.append(resultado.returncode)
            if resultado.returncode != 0:
                console.print(
                    f"[yellow]{t('toca.busca_dupla.falhou', rotulo=rotulo, codigo=resultado.returncode)}[/yellow]"
                )
        except OSError as exc:
            retornos.append(1)
            console.print(
                f"[yellow]{t('toca.busca_dupla.erro', rotulo=rotulo, exc=exc)}[/yellow]"
            )
    pausar()
    return retornos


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


def arquivos_com_extensao(pasta: str, extensoes: tuple[str, ...]) -> list[Path]:
    base = caminho_no_projeto(pasta)
    if not base.is_dir():
        return []
    extensoes_normalizadas = tuple(ext.lower() for ext in extensoes)
    return sorted(
        (
            path
            for path in base.iterdir()
            if path.is_file()
            and not path.name.startswith(".")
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
    """Retorna o alvo de limpeza esperado depois de converter PDF(s)."""
    from converter import slug

    entrada_path = caminho_no_projeto(entrada)
    saida_path = caminho_no_projeto(saida)
    if entrada_path.suffix.lower() == ".pdf":
        return caminho_para_comando(saida_path / f"{slug(entrada_path.stem)}.md")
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


def selecionar_com_setas(titulo: str, itens: list[str]) -> Optional[int]:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return -1

    try:
        import curses
    except ImportError:
        return -1

    def desenhar(stdscr: "curses.window") -> Optional[int]:
        curses.curs_set(0)
        stdscr.keypad(True)
        selecionado = 0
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


def selecionar_arquivo_markdown(pasta: str) -> Optional[str]:
    arquivos = arquivos_markdown(pasta)
    if not arquivos:
        console.print(f"[yellow]{t('toca.sel_md.sem_arquivos')}[/yellow]")
        return perguntar(t("toca.sel_md.arquivo_especifico"))

    itens = [t("toca.sel_md.todos")] + [path.name for path in arquivos]
    indice = selecionar_com_setas(t("toca.sel_md.titulo"), itens)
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
) -> Optional[str]:
    pasta = perguntar(t("comum.pasta_listar"), pasta_padrao)
    arquivos = arquivos_com_extensao(pasta, extensoes)
    if not arquivos:
        console.print(f"[yellow]{t('comum.sem_compativeis')}[/yellow]")
        return perguntar(prompt_manual, pasta)

    itens = [rotulo_todos] + [path.name for path in arquivos]
    indice = selecionar_com_setas(titulo, itens)
    if indice is None:
        return None
    if indice == -1:
        console.print(f"\n[bold]{titulo}[/bold]")
        for numero, item in enumerate(itens):
            console.print(f"  [{numero}] {item}")
        while True:
            escolha = perguntar(t("comum.numero"), "0")
            if escolha.isdigit() and 0 <= int(escolha) < len(itens):
                indice = int(escolha)
                break
            console.print(f"[red]{t('comum.numero_invalido')}[/red]")

    if indice == 0:
        return pasta
    return caminho_para_comando(arquivos[indice - 1])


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


def chave_costura(path: Path) -> Optional[str]:
    match = re.match(r"^costura_\d{4}-\d{2}-\d{2}_(.+)\.md$", path.name)
    if not match:
        return None
    return match.group(1)


def selecionar_grupo_costuras() -> Optional[list[str]]:
    costuras = arquivos_markdown("fichas/costuras")
    grupos: dict[str, list[Path]] = {}
    for path in costuras:
        chave = chave_costura(path)
        if chave is None:
            continue
        grupos.setdefault(chave, []).append(path)

    if not grupos:
        console.print(f"[yellow]{t('toca.costuras.sem_grupos')}[/yellow]")
        arquivos = perguntar(t("toca.costuras.digitar"))
        return shlex.split(arquivos) if arquivos else None

    chaves = sorted(grupos, key=str.lower)
    itens = [
        t("toca.costuras.item", chave=chave, qtd=len(grupos[chave]))
        for chave in chaves
    ]
    indice = selecionar_com_setas(t("toca.costuras.titulo"), itens)
    if indice is None:
        return None
    if indice == -1:
        console.print(f"\n[bold]{t('toca.costuras.lista')}[/bold]")
        for numero, item in enumerate(itens, start=1):
            console.print(f"  [{numero}] {item}")
        while True:
            escolha = perguntar(t("comum.numero"), "1")
            if escolha.isdigit() and 1 <= int(escolha) <= len(itens):
                indice = int(escolha) - 1
                break
            console.print(f"[red]{t('comum.numero_invalido')}[/red]")

    selecionadas = sorted(grupos[chaves[indice]], key=lambda path: path.name)
    return [caminho_para_comando(path) for path in selecionadas]


def menu_cacar() -> None:
    cabecalho("CAÇAR")
    console.print(f"{t('toca.cacar.desc')}\n")
    opcoes = {
        "1": t("toca.cacar.op1"),
        "2": t("toca.cacar.op2"),
        "3": t("toca.cacar.op3"),
        "4": t("toca.cacar.op4"),
        "0": t("toca.voltar"),
    }
    escolha = escolher(t("toca.cacar.etapa"), opcoes, "4")
    if escolha == "0":
        return

    if escolha == "1":
        entrada = selecionar_alvo_em_pasta(
            t("toca.cacar.escolher_pdf"),
            PDFS_PADRAO,
            (".pdf",),
            t("toca.cacar.todos_pdfs"),
            t("toca.cacar.pdf_manual"),
        )
        if not entrada:
            return
        args = [PYTHON, script("converter.py"), entrada, "--saida", perguntar(t("toca.cacar.pasta_saida"), ".")]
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
            TEXTOS_PADRAO,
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
        args.append("--in-place")
        adicionar_flag(args, t("toca.cacar.notas_rodape"), "--converter-notas", True)
        adicionar_flag(args, t("toca.cacar.duvidas_ocr"), "--marcar-duvidas")
        adicionar_flag(args, t("toca.cacar.catalogar_final"), "--catalogar", True)
        rodar(args)
        return

    if escolha == "3":
        alvo = selecionar_alvo_em_pasta(
            t("toca.cacar.escolher_md_cat"),
            TEXTOS_PADRAO,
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
    )
    if not entrada:
        return
    saida = perguntar(t("toca.cacar.pasta_saida_md"), ".")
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
        limpar.extend(["--in-place", "--converter-notas", "--catalogar"])
        rodar(limpar)
    else:
        console.print(f"\n[red]{t('toca.cacar.erro_conv')}[/red]")


def menu_roer() -> None:
    cabecalho("ROER")
    modo = escolher_por_inicial(
        t("toca.roer.modo"),
        {
            "completo": t("toca.roer.modo.completo"),
            "indexar": t("toca.roer.modo.indexar"),
            "fichar": t("toca.roer.modo.fichar"),
            "retomar": t("toca.roer.modo.retomar"),
            "voltar": t("toca.voltar"),
        },
        "completo",
    )
    if modo == "voltar":
        return
    retomada = modo == "retomar"
    if retomada:
        modo = "completo"
    if modo == "fichar":
        console.print(f"\n[yellow]{t('toca.roer.aviso_fichar')}[/yellow]\n")
    elif modo == "indexar":
        console.print(f"\n[dim]{t('toca.roer.aviso_indexar')}[/dim]\n")
    perfil = escolher_numerado(
        t("toca.roer.perfil"),
        {
            "openai": t("toca.roer.perfil.openai"),
            "ollama": t("toca.roer.perfil.ollama"),
            "hibrido": t("toca.roer.perfil.hibrido"),
        },
        "openai",
    )
    pasta = perguntar(t("toca.roer.pasta_md"), TEXTOS_PADRAO)
    saida = perguntar(t("toca.roer.pasta_fichas"), "fichas/fichas-finais")
    if perfil in {"openai", "ollama"}:
        provedor_embedding = perfil
        rotulo_emb = t("toca.roer.emb_openai") if perfil == "openai" else t("toca.roer.emb_local")
        modelo_embedding = perguntar(rotulo_emb, modelo_embedding_padrao(provedor_embedding))
    else:
        provedor_embedding = escolher_numerado(
            t("toca.roer.prov_emb"),
            {"openai": t("toca.roer.prov.openai"), "ollama": t("toca.roer.prov.ollama")},
            "openai",
        )
        modelo_embedding = perguntar(t("toca.roer.modelo_emb"), modelo_embedding_padrao(provedor_embedding))
    leituras = perguntar(t("toca.roer.pasta_leituras"), "fichas/leituras-brutas")
    embeddings = perguntar(t("toca.roer.pasta_emb"), ".embeddings")
    sqlite = perguntar(t("toca.roer.sqlite"), "rato/biblioteca_referencias.sqlite")

    if perfil == "hibrido":
        provedor_leitura = escolher_numerado(
            t("toca.roer.prov_leitura"),
            {"ollama": t("toca.roer.prov.ollama"), "openai": t("toca.roer.prov.openai")},
            "ollama",
        )
    else:
        provedor_leitura = "openai" if perfil == "openai" else "ollama"
    if provedor_leitura == "openai":
        modelo_leitura = perguntar(t("toca.roer.mod_leitura_openai"), MODELO_TERRA)
    else:
        modelo_leitura = perguntar(t("toca.roer.mod_leitura_ollama"), MODELO_OLLAMA_PADRAO)

    provedor_ficha: Optional[str] = None
    modelo_ficha: Optional[str] = None
    if modo != "indexar":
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

    arquivo = selecionar_arquivo_markdown(pasta)
    if arquivo is None:
        return
    rodada_retomada: Optional[str] = None
    if retomada:
        if not arquivo:
            console.print(t("toca.roer.retomar_unico"))
            return
        if provedor_ficha == "openai" and modelo_ficha:
            rodada_retomada = escolher_numerado(
                t("toca.roer.retomar_de"),
                {
                    "ficha": t("toca.roer.retomar_ficha"),
                    "2": t("toca.roer.retomar_r2"),
                    "3": t("toca.roer.retomar_r3"),
                },
                "ficha",
            )
        else:
            rodada_retomada = "ficha"

    args = compor_comando_roer(
        PYTHON,
        modo=modo,
        pasta=pasta,
        saida=saida,
        leituras=leituras,
        embeddings=embeddings,
        sqlite=sqlite,
        provedor_embedding=provedor_embedding,
        modelo_embedding=modelo_embedding,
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
    limite = perguntar(t("toca.cacar.limite_arquivos"))
    if limite:
        args.extend(["--limite", limite])
    adicionar_flag(args, t("toca.roer.dry_run"), "--dry-run", padrao=True)
    adicionar_flag(args, t("toca.roer.forcar"), "--forcar")
    codigo = rodar(args)
    if codigo == 1:
        console.print(f"[yellow]{t('toca.roer.codigo1')}[/yellow]")
    elif codigo == 2:
        console.print(f"[red]{t('toca.roer.codigo2')}[/red]")
    elif codigo not in (None, 0):
        console.print(f"[red]{t('toca.roer.interrompido', codigo=codigo)}[/red]")


def menu_escavar() -> None:
    cabecalho("ESCAVAR")
    console.print(f"{t('toca.escavar.desc')}\n")
    leitura = selecionar_arquivo_em_pasta(
        t("toca.escavar.escolher"),
        "fichas/leituras-brutas",
        (".md",),
        t("toca.escavar.manual"),
    )
    if not leitura:
        return
    provedor = escolher_numerado(
        t("toca.escavar.provedor"),
        {"openai": t("toca.roer.perfil.openai"), "ollama": t("toca.roer.perfil.ollama")},
        "openai",
    )
    saida = perguntar(t("toca.escavar.saida"), "fichas/escavacoes")
    rotulo_modelo = t("toca.escavar.mod_openai") if provedor == "openai" else t("toca.escavar.mod_ollama")
    modelo = perguntar(rotulo_modelo, modelo_padrao_etapa("escavar", provedor))
    args = compor_comando_escavar(PYTHON, leitura=leitura, saida=saida, provedor=provedor, modelo=modelo)
    adicionar_flag(args, t("toca.escavar.forcar"), "--forcar")
    rodar(args)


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
            "0": t("toca.voltar"),
        },
        "2",
    )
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
        perfil = escolher_numerado(
            t("toca.farejar.perfil_emb"),
            {
                "ollama": t("toca.farejar.emb_ollama"),
                "openai": t("toca.farejar.emb_openai"),
                "ambos": t("toca.farejar.emb_ambos"),
            },
            "ollama",
        )
        if perfil == "ambos":
            modelo_bge = perguntar(t("toca.farejar.mod_bge"), modelo_embedding_padrao("ollama"))
            modelo_openai = perguntar(t("toca.farejar.mod_openai_busca"), modelo_embedding_padrao("openai"))
            comandos = compor_comandos_farejar_busca_dupla(
                PYTHON,
                consulta=consulta,
                busca=busca,
                modelo_ollama=modelo_bge,
                modelo_openai=modelo_openai,
            )
            rodar_buscas_conceituais_separadas(comandos)
            return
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
        else:
            provedor_embedding = escolher_numerado(t("toca.roer.prov_emb"), {"ollama": "Ollama", "openai": "OpenAI"}, "ollama")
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
            args.extend([
                "--busca",
                busca,
                "--embedding",
                perguntar(t("toca.roer.modelo_emb"), "bge-m3"),
                "--provedor-embedding",
                "ollama",
                "--provedor-chat",
                "openai",
                "--modelo-chat",
                perguntar(t("toca.farejar.mod_chat"), MODELO_TERRA),
                "--provedor-relacoes",
                "openai",
                "--modelo-relacoes",
                perguntar(t("toca.farejar.mod_relacoes"), MODELO_TERRA),
            ])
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
    rodar(args, confirmar_antes=escolha != "6")


def menu_digerir() -> None:
    cabecalho("DIGERIR")
    args = [PYTHON, script("digerir.py")]
    modo = escolher(
        t("toca.roer.modo"),
        {
            "1": t("toca.digerir.op1"),
            "2": t("toca.digerir.op2"),
            "3": t("toca.digerir.op3"),
            "0": t("toca.voltar"),
        },
        "1",
    )
    if modo == "0":
        return

    provedor = escolher_numerado(
        t("toca.escavar.provedor"),
        {"openai": t("toca.roer.perfil.openai"), "ollama": t("toca.roer.perfil.ollama")},
        "openai",
    )
    modelo = perguntar(
        t("toca.escavar.mod_openai") if provedor == "openai" else t("toca.escavar.mod_ollama"),
        modelo_padrao_etapa("digerir", provedor),
    )
    args = compor_comando_digerir(PYTHON, provedor=provedor, modelo=modelo)

    if modo == "2":
        args.extend(["--modo", "costura"])
        arquivo = selecionar_arquivo_em_pasta(
            t("toca.digerir.escolher_ficha"),
            "fichas/fichas-finais",
            (".md",),
            t("toca.digerir.manual_ficha"),
        )
        if not arquivo:
            return
        args.extend(["--arquivos", arquivo])
        adicionar_flag(args, t("toca.digerir.salvar_costura"), "--salvar", True)
        rodar(args)
        return

    if modo == "3":
        args.extend(["--modo", "comparar-costuras"])
        selecao = escolher(
            t("toca.digerir.selecao"),
            {
                "1": t("toca.digerir.sel_grupo"),
                "2": t("toca.digerir.sel_manual"),
                "0": t("toca.voltar"),
            },
            "1",
        )
        if selecao == "0":
            return
        if selecao == "1":
            arquivos_lista = selecionar_grupo_costuras()
            if not arquivos_lista:
                return
        else:
            arquivos = perguntar(t("toca.costuras.digitar"))
            if not arquivos:
                return
            arquivos_lista = shlex.split(arquivos)
        args.extend(["--arquivos", *arquivos_lista])
        adicionar_flag(args, t("toca.digerir.salvar_comp"), "--salvar", True)
        rodar(args)
        return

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


def renderizar_menu_principal() -> Table:
    tabela = Table(show_header=False, box=None)
    tabela.add_row("[1]", f"[bold]{t('toca.menu.cacar.titulo')}[/bold]", t("toca.menu.cacar.desc"))
    tabela.add_row("[2]", "[bold]ROER[/bold]", t("toca.menu.roer.desc"))
    tabela.add_row("[3]", "[bold]ESCAVAR[/bold]", t("toca.menu.escavar.desc"))
    tabela.add_row("[4]", "[bold]FAREJAR[/bold]", t("toca.menu.farejar.desc"))
    tabela.add_row("[5]", "[bold]DIGERIR[/bold]", t("toca.menu.digerir.desc"))
    tabela.add_row("[6]", "[bold]TOCA[/bold]", t("toca.menu.toca.desc"))
    tabela.add_row(
        "[7]",
        f"[bold]{t('toca.menu.idioma.titulo')}[/bold]",
        t("toca.menu.idioma.desc", atual=obter_idioma().upper()),
    )
    tabela.add_row("[0]", t("toca.menu.sair"), "")
    return tabela


def menu() -> None:
    while True:
        cabecalho()
        console.print(renderizar_menu_principal())

        escolha = perguntar(t("toca.menu.escolher_opcao"))
        if escolha == "1":
            menu_cacar()
        elif escolha == "2":
            menu_roer()
        elif escolha == "3":
            menu_escavar()
        elif escolha == "4":
            menu_farejar()
        elif escolha == "5":
            menu_digerir()
        elif escolha == "6":
            menu_toca()
        elif escolha == "7":
            menu_idioma()
        elif escolha == "0":
            console.print(f"\n[green]{t('toca.despedida')}[/green]")
            break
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
