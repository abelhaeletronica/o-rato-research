"""Leitor Textual das investigações do Farejar."""

import asyncio
import html
import re
import threading
from textwrap import wrap

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Markdown, OptionList, Select, Static

from ranking_farejar import formatar_pontuacoes
from fichas_farejar import texto_recuperado, chave, rotulo_passagem, por_autor, referencia
from fts_busca_integral import palavras_consulta
from investigacoes import (Arquivo, MARCA, METODOS, NATUREZAS, confirmado,
                            intervalo_resultado, metodo_resultado, metodos_busca, passagem, intervalos_perguntas)
from orcamentos_roer import MODELO_OLLAMA_PADRAO, MODELO_TERRA


def passagem_destacada(r):
    """Destaque de apresentação, sem alterar a fonte nem a ficha."""
    ctx = r.get("contexto")
    texto = passagem(r)
    if not ctx or r.get("evidencia", {}).get("estado") != "verificado":
        return texto
    janela = r.get("multivetores", {}).get("janela") or r["evidencia"]
    a, b = janela["inicio"] - ctx["inicio"], janela["fim"] - ctx["inicio"]
    if not 0 <= a < b <= len(texto) or texto[a:b] != texto_recuperado(r):
        return texto
    # Delimitadores Markdown devem ficar dentro dos espaços e das quebras de linha.
    nucleo = re.sub(r"(?m)^(\s*?)(\S(?:[^\n]*\S)?)([ \t]*)$", r"\1**\2**\3", texto[a:b])
    return texto[:a] + nucleo + texto[b:]


def previa_passagem(r, consulta, largura):
    """Mostra uma janela contínua sem alterar a evidência usada na seleção."""
    linhas = wrap(" ".join(texto_recuperado(r).split()), width=largura, break_on_hyphens=False)
    if len(linhas) <= 5:
        return "\n".join(linhas)
    termos = set(palavras_consulta(consulta))
    termos.update(a["passagem"].lower() for a in r.get("multivetores", {}).get("alinhamentos", []))
    acertos = [termos.intersection(re.findall(r"[^\W_]+(?:-[^\W_]+)*", linha.lower()))
               for linha in linhas]

    def relevancia(i):
        janela = acertos[i:i + 5]
        return len(set().union(*janela)), sum(map(len, janela[1:4]))

    inicio = max(range(len(linhas) - 4), key=relevancia)
    trecho = "\n".join(linhas[inicio:inicio + 5])
    return ("… " if inicio else "") + trecho + (" …" if inicio + 5 < len(linhas) else "")


def ligar_perguntas(corpo):
    """Cria links locais só na cópia apresentada pelo leitor."""
    partes, questoes = [], []
    cursor = 0
    for inicio, fim, pergunta in intervalos_perguntas(corpo):
        questoes.append(pergunta)
        rotulo = re.sub(r"([\\\[\]])", r"\\\1", pergunta)
        partes.extend((corpo[cursor:inicio], f"[{rotulo}](pergunta-{len(questoes)})"))
        cursor = fim
    partes.append(corpo[cursor:])
    return "".join(partes), questoes


def renderizar(texto):
    if MARCA in texto:
        texto = texto[:texto.rfind(MARCA)].rstrip()
    corpo = re.sub(r"\A---\n.*?\n---\n", "", texto, count=1, flags=re.S)
    extras = []

    def detalhe(m):
        titulo, conteudo = m.groups()
        extras.append((titulo, html.unescape(re.sub(r"<br\s*/?>", "\n", conteudo))))
        return f"[{titulo} ↗](interno-{len(extras)})"

    corpo = re.sub(r'<a id="trecho-(\d+)"></a>\s*### \[\d+\] ([^\n]+)',
                   r"### Trecho \1\n\n**\2**", corpo)
    return re.sub(
        r"<details><summary>(.*?)</summary>\s*<p>(.*?)</p>\s*</details>", detalhe, corpo, flags=re.S
    ), extras


class Formulario(ModalScreen):
    BINDINGS = [("escape", "cancelar", "Voltar")]
    CSS = """
    Formulario { align: center middle; background: #10191ddd; }
    Formulario VerticalScroll { width: 82; max-width: 98%; height: auto; max-height: 96%;
        background: #213032; padding: 1 2; border: round #91d6c6; }
    Formulario Static { color: #ffcd95; }
    Formulario Button { width: 1fr; }
    """

    def __init__(self, editar, dados):
        super().__init__()
        self.editar, self.dados = editar, dados

    def compose(self):
        d = self.dados
        with VerticalScroll():
            yield Static("Pergunta para a reflexão" if self.editar else "Nova busca no corpus")
            yield Input(
                d.get("pergunta", ""), placeholder="O que deseja investigar?", id="pergunta"
            )
            if self.editar:
                yield Static("Geração · a opção externa envia os trechos selecionados")
                yield Select(
                    [("Ollama · local", "ollama"), ("OpenAI · externa", "openai")],
                    value=d["gerador"],
                    allow_blank=False,
                    id="gerador",
                )
                yield Input(d["modelo"], placeholder="Modelo", id="modelo")
                yield Select(
                    [
                        ("Excertos · 1.400 e 1.600 caracteres", False),
                        ("Originais verificados integrais", True),
                    ],
                    value=d["integrais"],
                    allow_blank=False,
                    id="integrais",
                )
            else:
                yield Static("Método de pesquisa")
                yield Select(
                    [
                        ("Híbrida", "hibrida"),
                        ("Semântica", "conceitual"),
                        ("Lexical · índice textual local", "palavras"),
                        ("Comparar os três métodos", "todos"),
                    ],
                    value=d.get("busca", "hibrida"),
                    allow_blank=False,
                    id="busca",
                )
                yield Static("Fontes aprovadas do corpus · BGE-M3 local para busca semântica")
                yield Static("Escala de pesquisa")
                yield Select([("Passagens", "passagens"), ("Documentos distintos", "documentos")],
                             value=d.get("escala", "passagens"), allow_blank=False, id="escala")
                yield Static("Máximo por método", id="rotulo_limite")
                yield Input(str(d.get("limite", 30)), type="integer", id="limite")
                yield Static("Máximo de passagens por documento", id="rotulo_passagens")
                yield Input(str(d.get("passagens_por_documento", 5)), type="integer",
                            id="passagens_por_documento")
                yield Static("Reranqueamento local")
                yield Select([("Desativado", False), ("Comparar multivetores", True)],
                             value=d.get("multivetores", False), allow_blank=False,
                             id="multivetores")
            with Horizontal():
                yield Button("Aplicar" if self.editar else "Buscar", id="ok", variant="success")
                yield Button("Voltar · Esc", id="cancelar")

    def on_mount(self):
        self.query_one("#pergunta").focus()
        if not self.editar:
            self.mostrar_limites(self.query_one("#escala", Select).value)

    def mostrar_limites(self, escala):
        docs = escala == "documentos"
        self.query_one("#rotulo_limite", Static).update(
            "Máximo de documentos por método" if docs else "Máximo de passagens por método")
        for seletor in ("#rotulo_passagens", "#passagens_por_documento"):
            self.query_one(seletor).display = docs

    def on_select_changed(self, event: Select.Changed):
        if event.select.id == "escala":
            self.mostrar_limites(event.value)
        if event.select.id == "gerador" and event.value in ("ollama", "openai"):
            modelo = self.query_one("#modelo", Input)
            if modelo.value in (MODELO_TERRA, MODELO_OLLAMA_PADRAO):
                modelo.value = MODELO_TERRA if event.value == "openai" else MODELO_OLLAMA_PADRAO

    def action_cancelar(self):
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "cancelar":
            self.action_cancelar()
        else:
            self.aplicar()

    def on_input_submitted(self):
        self.aplicar()

    def aplicar(self):
        dados = {w.id: w.value.strip() for w in self.query(Input)}
        dados.update({w.id: w.value for w in self.query(Select)})
        if not dados["pergunta"] or not dados.get("modelo", "ok"):
            self.notify("Preencha os campos.")
            return
        if not self.editar:
            if not dados["limite"].isdigit() or not 1 <= int(dados["limite"]) <= 500:
                self.notify("Use um limite entre 1 e 500.")
                return
            dados["limite"] = int(dados["limite"])
            valor = dados.pop("passagens_por_documento")
            if dados["escala"] == "documentos":
                if not valor.isdecimal() or not 1 <= int(valor) <= 500:
                    self.notify("Use entre 1 e 500 passagens por documento.")
                    return
                dados["passagens_por_documento"] = int(valor)
            dados["consulta"] = dados.pop("pergunta")
        self.dismiss(dados)


class EscolhaGeracao(ModalScreen):
    BINDINGS = [("escape", "cancelar", "Voltar")]

    def __init__(self, metodos):
        super().__init__()
        self.metodos = metodos

    def compose(self):
        with VerticalScroll():
            yield Static("Como gerar as fichas?")
            yield Button("Uma ficha conjunta", id="conjunta")
            yield Button("Uma ficha por método selecionado", id="separadas")
            for m in self.metodos:
                yield Button("Somente " + METODOS[m], id="gerar_" + m)
            yield Button("Voltar", id="cancelar")

    def action_cancelar(self):
        self.dismiss(None)

    def on_button_pressed(self, event):
        event.stop()
        self.dismiss(None if event.button.id == "cancelar" else event.button.id.removeprefix("gerar_"))


class ConfirmarGeracao(ModalScreen):
    BINDINGS = [("s", "sim", "Gerar"), ("n", "nao", "Cancelar"), ("escape", "nao", "Cancelar")]
    CSS = """
    ConfirmarGeracao { align: center middle; background: #10191ddd; }
    ConfirmarGeracao VerticalScroll { width: 74; max-width: 98%; height: auto; max-height: 96%;
        background: #213032; padding: 1 2; border: round #91d6c6; }
    ConfirmarGeracao Horizontal { height: 3; }
    ConfirmarGeracao Button { width: 1fr; }
    ConfirmarGeracao #aviso_envio { color: #ffbf82; }
    """

    def __init__(self, estado, itens, escolha):
        super().__init__()
        self.dados = estado
        self.escolha = escolha
        self.itens = [itens[i-1] for i in estado["selecionados"]
                      if escolha in ("conjunta", "separadas")
                      or metodo_resultado(itens[i-1], estado) == escolha]

    def compose(self):
        d = self.dados
        unicos = list({chave(r): r for r in self.itens}.values())
        originais = sum(map(confirmado, unicos))
        derivados = sum(r["evidencia"]["estado"] == "verificado" for r in unicos) - originais
        obras = {r["obra_id"] for r in unicos if r.get("obra_id") is not None}
        modo = {"conjunta": "Ficha conjunta", "separadas": "Uma ficha por método selecionado",
                **METODOS}[self.escolha]
        with VerticalScroll():
            yield Static(f"{modo}\n\n{d['pergunta']}\n\n"
                         f"{len(self.itens)} marcações · {len(unicos)} passagens distintas\n"
                         f"Obras identificadas: {len(obras)}\n"
                         f"Originais verificados: {originais}\n"
                         f"Derivados verificados: {derivados}\n"
                         f"Pistas: {len(unicos)-originais-derivados}\n\n"
                         f"Modelo: {d['modelo']} · {d['gerador']}", markup=False)
            if not originais:
                yield Static("Sem originais verificados para fundamentar a análise.")
            if d["gerador"] == "openai":
                yield Static("Envio externo à OpenAI da pergunta, dos originais e dos dados bibliográficos.",
                             id="aviso_envio")
            yield Static("\nConfirmar geração? (S/n)")
            with Horizontal():
                yield Button("S · Gerar", id="sim", variant="success")
                yield Button("N · Cancelar", id="nao")

    def on_mount(self):
        self.query_one("#sim").focus()

    def action_sim(self):
        self.dismiss(True)

    def action_nao(self):
        self.dismiss(False)

    def on_button_pressed(self, event):
        event.stop()
        self.dismiss(event.button.id == "sim")


class Leitor(App):
    TITLE = "Toca · Farejar"
    CSS = """
    Screen { background: #141d22; color: #ece5d6; }
    #marca { height: 1; background: #263638; color: #efbd87; text-style: bold; padding: 0 2; }
    #abas-metodos { height: 3; display: none; }
    #colunas { height: 1fr; display: none; align: left top; }
    .coluna { width: 1fr; height: 1fr; border-right: solid #314143; }
    .coluna-titulo { height: 1; background: #263638; color: #ffcd95; padding: 0 1; }
    .coluna OptionList { height: 1fr; }
    Horizontal { height: 3; align: center middle; background: #1c292e; }
    Button { min-width: 0; width: 1fr; height: 3; border: none; background: #1c292e; color: #c1cfce; }
    Button.ativo { background: #314445; color: #ffcd95; text-style: bold; }
    #filtrar { height: 1; width: 100%; padding: 0 2; content-align: left middle; color: #ffcd95; }
    #filtrar.ativo { background: #31534f; color: #ffffff; }
    #estado { height: auto; padding: 0 2; color: #91d6c6; background: #213032; }
    VerticalScroll, OptionList { height: 1fr; border: none; padding: 0 1; scrollbar-size: 1 1; }
    OptionList { background: #141d22; }
    OptionList > .option-list--option-highlighted { background: #314a50; color: #ffffff; }
    Markdown { max-width: 102; margin: 0 1; padding: 0 2; color: #eae5da; }
    VerticalScroll { align-horizontal: center; }
    MarkdownH1 { background: #233437; color: #ffd1a1; padding: 0 1; margin: 1 0 0 0; height: auto; border: none; }
    MarkdownHeader { margin: 1 0 0 0; }
    MarkdownH2 { color: #98ded0; border: none; padding: 0; }
    MarkdownH3 { color: #ffc489; }
    MarkdownBlockQuote { border-left: thick #c88559; background: #1b292e; }
    #ajuda { height: auto; padding: 0 1; background: #314143; color: #ffdbad; }
    """
    BINDINGS = [
        ("right", "expandir(True)", "Expandir"),
        ("left", "expandir(False)", "Recolher"),
        Binding("space", "marcar", priority=True),
        ("1", "metodo('palavras')", "Lexical"),
        ("2", "metodo('conceitual')", "Semântica"),
        ("3", "metodo('hibrida')", "Híbrida"),
        ("4", "metodo('multivetores')", "Multivetores"),
        ("q", "sair", "Sair"),
        ("escape", "voltar", "Voltar"),
        ("b", "inicio", "Buscas"),
        ("n", "nova", "Nova"),
        ("f", "fichas", "Fichas"),
        ("s", "rever", "Seleção"),
        ("v", "filtrar", "Filtro"),
        ("g", "gerar", "Gerar"),
        ("e", "editar", "Editar"),
        ("p", "perguntas", "Perguntas"),
        ("t", "refazer", "Refazer busca"),
        ("r", "resultados", "Resultados"),
        ("a", "anterior", "Origem"),
        ("d", "detalhes", "Detalhes"),
        ("i", "pedidos", "Pedidos"),
        ("l", "antigas", "Fichas antigas"),
    ]

    def __init__(self, arquivo=None, pergunta_inicial=""):
        super().__init__()
        self.arquivo = arquivo or Arquivo()
        self.pergunta_inicial = pergunta_inicial
        self.estado = None
        self.tela = "inicio"
        self.ocupado = self.filtro = False
        self.pos = 0
        self.colunas_ativas = False
        self.indices_colunas = {}
        self.grupos = {}
        self.expandidos = set()
        self.cancelar_busca = None

    def compose(self) -> ComposeResult:
        yield Static("T O C A    /    F A R E J A R", id="marca")
        with Horizontal():
            for tecla, acao, nome in [
                ("N", "nova", "Nova"),
                ("B", "inicio", "Buscas"),
                ("R", "resultados", "Resultados"),
                ("F", "fichas", "Fichas"),
                ("L", "antigas", "Arquivo"),
            ]:
                yield Button(tecla + "  " + nome, id=acao)
        with Horizontal(id="abas-metodos"):
            for m, nome in METODOS.items():
                yield Button(nome, id="aba_" + m)
        yield Static(id="estado", markup=False)
        yield Button("V · Só originais verificados", id="filtrar")
        yield OptionList(id="lista", markup=False)
        with Horizontal(id="colunas"):
            for m in ("palavras", "conceitual", "hibrida"):
                with Vertical(classes="coluna"):
                    yield Static(METODOS[m], classes="coluna-titulo")
                    yield OptionList(id="col_" + m, markup=False)
        for nome in ("pagina", "painel"):
            with VerticalScroll(id=nome):
                yield Markdown(open_links=False)
        yield Static(id="ajuda", markup=False)

    def on_mount(self):
        self.theme = "textual-dark"
        self.action_inicio()
        if self.pergunta_inicial:
            self.call_after_refresh(self.action_nova, self.pergunta_inicial)

    def check_action(self, action, parameters):
        if self.ocupado and action == "voltar" and self.cancelar_busca is not None:
            return True
        return not self.ocupado and not isinstance(self.screen, ModalScreen)

    def on_button_pressed(self, event: Button.Pressed):
        if not self.ocupado:
            if event.button.id.startswith("aba_"):
                self.mudar_metodo(event.button.id[4:])
            else:
                getattr(self, "action_" + event.button.id)()

    def mostrar(self, tela, titulo, ajuda, alvo="lista"):
        self.tela = tela
        self.colunas_ativas = False
        self.query_one("#colunas").display = False
        abas = self.query_one("#abas-metodos")
        abas.display = (tela in ("resultados", "trecho") and self.estado is not None
                        and len(self.estado.get("metodos", [])) > 1)
        for nome in ("lista", "pagina", "painel"):
            self.query_one("#" + nome).display = nome == alvo
        for b in self.query(Button):
            if b.id == "filtrar":
                b.display = tela == "resultados"
                b.set_class(self.filtro, "ativo")
                b.label = ("V · Mostrar todos os resultados" if self.filtro
                           else "V · Só originais verificados")
                continue
            if b.id.startswith("aba_"):
                b.set_class(b.id == "aba_" + getattr(self, "metodo_ativo", ""), "ativo")
                b.display = self.estado is not None and b.id[4:] in self.estado.get("metodos", [])
                b.disabled = self.ocupado
                continue
            b.set_class(b.id == tela, "ativo")
            b.disabled = self.ocupado or (not self.estado and b.id in ("resultados", "fichas"))
        self.query_one("#estado", Static).update(titulo)
        self.query_one("#ajuda", Static).update(ajuda + "   Q sair")
        self.alvo = self.query_one("#" + alvo)
        self.alvo.focus()

    def lista(self, tela, titulo, ajuda, linhas, pos=0):
        self.mostrar(tela, titulo, ajuda)
        lista = self.query_one("#lista", OptionList)
        lista.clear_options().add_options(linhas)
        if lista.option_count:
            lista.highlighted = min(pos, lista.option_count - 1)
            self.call_after_refresh(lista.scroll_to_highlight)

    def pagina(self, tela, titulo, ajuda, texto=None, alvo="pagina"):
        self.mostrar(tela, titulo, ajuda, alvo)
        if texto is not None:
            painel = self.query_one("#" + alvo)
            painel.query_one(Markdown).update(texto)
            painel.scroll_home(animate=False)

    def processar(self, aviso, tarefa, sucesso):
        anterior = self.tela
        self.ocupado = True
        self.mostrar("espera", aviso, "Aguarde a conclusão.", "painel")
        self.query_one("#painel Markdown", Markdown).update("## " + aviso)

        async def executar():
            try:
                valor = await asyncio.to_thread(tarefa)
            except Exception as erro:
                self.ocupado = False
                self.restaurar(anterior)
                self.notify(str(erro), severity="information" if self.cancelar_busca
                            and self.cancelar_busca.is_set() else "error", timeout=10)
            else:
                self.ocupado = False
                sucesso(valor)
            finally:
                self.cancelar_busca = None

        self.run_worker(executar())

    def restaurar(self, tela):
        if tela == "ficha":
            self.ver_ficha(self.registro)
        elif tela == "perguntas":
            self.action_perguntas()
        elif tela == "selecao":
            self.action_rever()
        elif tela == "inicio":
            self.action_inicio()
        else:
            self.action_resultados()

    def action_inicio(self):
        self.historico = list(self.arquivo.historico())
        linhas = ["＋  Nova investigação"]
        for e in self.historico:
            data = e["id"]
            origem = " ↳ continuação" if e["origem"] else ""
            linhas.append(
                f"{data[6:8]}/{data[4:6]} {data[9:11]}h{data[11:13]}  {e['pergunta']}{origem}\n"
                f"   {e['total']} resultados · {len(e['selecionados'])} marcados · {len(e['fichas'])} fichas"
            )
        self.lista(
            "inicio",
            "Investigações guardadas neste computador",
            "↑↓ escolher   Enter abrir   N nova",
            linhas,
        )

    def action_refazer(self):
        if self.tela == "ficha":
            self.action_nova(self.estado["consulta"], {"busca": self.estado["id"],
                                                       "ficha": self.registro["id"]})

    def action_nova(self, pergunta="", origem=None):
        dados = dict(self.estado) if origem else {}
        dados["pergunta"] = pergunta

        def enviar(d):
            if not d:
                self.call_after_refresh(self.alvo.focus)
            else:
                self.cancelar_busca = threading.Event()
                self.processar(
                    "Pesquisando o corpus… · Esc cancelar",
                    lambda: self.arquivo.buscar(**d, origem=origem, cancelar=self.cancelar_busca),
                    self.abrir,
                )

        self.push_screen(Formulario(False, dados), enviar)

    def abrir(self, resultado):
        self.estado, self.itens = resultado
        if not self.estado.get("compacta"):
            self.estado["verificados"] = sum(map(confirmado, self.itens))
        self.expandidos.clear()
        if self.estado.get("compacta"):
            self.ver_ficha(self.estado["fichas"][-1])
            return
        self.metodo_ativo = self.estado.get("metodos", [self.estado["busca"]])[0]
        if self.estado.get("escala") == "documentos" and self.estado["busca"] == "hibrida":
            self.metodo_ativo = "hibrida"
        self.pos = 0
        self.filtro = False
        self.action_resultados()

    def chave_grupo(self, i):
        if isinstance(i, tuple):
            return i
        r = self.itens[i]
        metodo = metodo_resultado(r, self.estado)
        if r.get("posicao_passagem"):
            return metodo, "documento", r["doc_uid"]
        # As buscas sem escala guardavam a vista histórica agrupada por obra.
        if self.estado.get("escala"):
            return metodo, "item", i
        if r.get("obra_id") is not None:
            return metodo, "obra", r["obra_id"]
        uid = r.get("evidencia", {}).get("doc_uid") or r.get("doc_uid")
        return (metodo, "documento", uid) if uid else (metodo, "item", i)

    def agrupar(self, indices):
        # Mantém os índices originais usados nas marcações e na geração.
        grupos = {}
        for i in indices:
            grupos.setdefault(self.chave_grupo(i), []).append(i)
        visiveis = []
        for chave, membros in grupos.items():
            for n, i in enumerate(membros, 1):
                self.grupos[i] = (membros, n)
            if self.itens[membros[0]].get("posicao_passagem"):
                # Cabeçalhos só existem na vista. As posições guardadas são passagens.
                self.grupos[chave] = (membros, 0)
                visiveis.append(chave)
                if chave in self.expandidos:
                    visiveis.extend(membros)
            else:
                visiveis.extend(membros if chave in self.expandidos else membros[:1])
        return visiveis

    def action_expandir(self, abrir):
        if self.tela != "resultados" or self.pos not in self.indices:
            return
        membros, _ = self.grupos[self.pos]
        chave = self.chave_grupo(self.pos)
        if (len(membros) == 1 and chave not in self.grupos) or abrir == (chave in self.expandidos):
            return
        if abrir:
            self.expandidos.add(chave)
        else:
            self.expandidos.remove(chave)
            self.pos = chave if chave in self.grupos else membros[0]
        self.action_resultados()

    def cabecalho_documento(self, chave):
        membros, _ = self.grupos[chave]
        r = self.itens[membros[0]]
        seta = "▾" if chave in self.expandidos else "▸"
        t = Text(f"{seta} {r['posicao_metodo']}. {referencia(r)}", style="bold #f2e7d6")
        t.append("\n  " + por_autor(r), style="#ffcb91")
        if r.get("metodo_pesquisa") == "hibrida":
            t.append(f"\n  RRF {r['score_rrf']:.5f}", style="#93d8be")
            for canal, pos in r["ranking_documental"].items():
                nome = "BM25" if canal == "palavras" else "BGE"
                t.append(f" · {nome} #{pos}")
        elif r.get("multivetores"):
            t.append(f"\n  MaxSim {r['multivetores']['score']:.4f}", style="#93d8be")
        elif "score_bm25" in r:
            t.append(f"\n  BM25 {r['score_bm25']:.4f}", style="#93d8be")
        else:
            t.append(f"\n  BGE {r['score']:.4f}", style="#93d8be")
        marcados = sum(j + 1 in self.estado["selecionados"] for j in membros)
        total = len(membros)
        t.append(f"\n  {total} " + ("passagem" if total == 1 else "passagens"), style="#93d8be")
        if marcados:
            t.append(f" · {marcados} " + ("marcada" if marcados == 1 else "marcadas"), style="#ffbf82")
        t.append("\n")
        return t

    def linha(self, i):
        if isinstance(i, tuple):
            return self.cabecalho_documento(i)
        r = self.itens[i]
        if r.get("posicao_passagem"):
            marca = "●" if i + 1 in self.estado["selecionados"] else "○"
            t = Text(f"   {marca} {r['posicao_metodo']}.{r['posicao_passagem']}  ", style="#ffbf82")
            if r.get("multivetores"):
                nota = f"MaxSim {r['multivetores']['score']:.4f}"
            elif "score_bm25" in r:
                nota = f"BM25 documental {r['score_bm25']:.4f}"
            else:
                nota = f"BGE {r['score']:.4f}"
            t.append(nota + " · " + rotulo_passagem(r), style="#93d8be")
            largura = self.size.width // (3 if self.colunas_ativas else 1)
            t.append("\n    " + previa_passagem(r, self.estado["consulta"], max(18, largura-10)) + "\n",
                     style="#c6d6d9")
            return t
        t = Text(" ● " if i + 1 in self.estado["selecionados"] else " ○ ", style="#ffbf82")
        t.append(f"{i + 1:02}  ", style="bold")
        t.append(
            rotulo_passagem(r) + "  ",
            style="#93d8be" if confirmado(r) else "#ffbd87",
        )
        if r.get("recuperacao_lexical") == "like_legado":
            t.append("LIKE legado · ", style="bold #ffbd87")
        largura = max(18, self.size.width // 3 - 6) if self.colunas_ativas else max(28, self.size.width - 6)
        if r.get("posicao_metodo"):
            t.append(f"#{r['posicao_metodo']} ", style="bold")
        t.append("\n" + por_autor(r), style="bold #ffcb91")
        t.append("\n" + referencia(r), style="bold #f2e7d6")
        previa = previa_passagem(r, self.estado.get("consulta", ""), largura - 4)
        t.append("\n" + previa, style="#c6d6d9")
        if r.get("metodo_pesquisa") == "hibrida":
            t.append(f"\n     RRF {r.get('score_hibrido', 0):.5f}", style="#93d8be")
        elif r.get("metodo_pesquisa") == "multivetores":
            multi = r["multivetores"]
            origens = list(multi["origens"].values())
            anterior = min(origens) if origens else None
            marca = (" · fora do corte" if anterior and anterior > self.estado["limite"]
                     else f" · origem #{anterior}" if anterior else "")
            t.append(f"\n     MaxSim {multi['score']:.4f}{marca}", style="#93d8be")
        elif r.get("metodo_pesquisa") == "palavras" and "score_bm25" in r:
            t.append(f"\n     BM25 {r['score_bm25']:.4f}", style="#93d8be")
        elif r.get("metodo_pesquisa") == "conceitual":
            t.append(f"\n     Cosseno {r.get('score', 0):.4f}", style="#93d8be")
        membros, n = self.grupos.get(i, ([i], 1))
        if len(membros) > 1:
            if n == 1:
                aberto = self.chave_grupo(i) in self.expandidos
                marcados = sum(j + 1 in self.estado["selecionados"] for j in membros)
                acao = "← recolher" if aberto else "→ expandir"
                resumo = f"{len(membros)} trechos · {acao}"
                if marcados:
                    resumo += f" · {marcados} " + ("marcado" if marcados == 1 else "marcados")
                t.append("\n" + resumo, style="bold #ffcb91")
            else:
                t.append(f"  ↳ trecho {n}/{len(membros)}", style="#ffcb91")
        t.append("\n")
        return t

    def lista_ativa(self):
        id_lista = "col_" + self.metodo_ativo if self.colunas_ativas else "lista"
        return self.query_one("#" + id_lista, OptionList)

    def ativar_coluna(self, metodo):
        if not self.colunas_ativas or metodo not in self.indices_colunas:
            return
        mudou = metodo != self.metodo_ativo
        self.metodo_ativo = metodo
        self.indices = self.indices_colunas[metodo]
        if mudou:
            self.atualizar_resumo()
        lista = self.lista_ativa()
        if lista.highlighted is not None and lista.highlighted < len(self.indices):
            self.pos = self.indices[lista.highlighted]

    def detalhes_resultado(self, i):
        r = self.itens[i]
        linhas = []
        for canal, dados in r.get("ranking_origem", {}).items():
            nome = {"palavras": "Lexical", "conceitual": "Semântica",
                    "conceitual_originais": "Semântica original",
                    "conceitual_leituras": "Semântica de leituras"}.get(canal, canal)
            valor = dados.get("valor")
            escala = "posição documental" if r.get("posicao_passagem") and not r.get("multivetores") else "posição"
            linhas.append(f"- {nome} · {escala} {dados['posicao']} · {dados['metrica']}"
                          + (f" {valor:.5f}" if isinstance(valor, (float, int)) else ""))
            if "recuperacao" in dados:
                linhas.append(f"  Recuperação lexical · {dados['recuperacao']}"
                              + (f" · {dados['motivo_fallback']}" if dados.get("motivo_fallback") else ""))
                linhas.append("  SQL LIKE na recuperação · "
                              + ("utilizado" if dados["recuperacao"] == "like_legado" else "não utilizado"))
        if r.get("metodo_pesquisa") == "hibrida":
            linhas.append(f"- RRF · {r.get('score_hibrido', 0):.6f} · constante 60"
                          + (" · por documento" if r.get("rrf_unidade") == "documento" else ""))
            for canal, pos in r.get("ranking_documental", {}).items():
                linhas.append(f"  - {canal} · documento #{pos}")
        multi = r.get("multivetores")
        if multi:
            janela = multi["janela"]
            linhas += [f"- MaxSim · {multi['score']:.5f}",
                       f"- Janela pontuada · {janela['caminho']} · {janela['inicio']}–{janela['fim']}",
                       f"- Truncamento por tokens · {'sim' if multi['truncado'] else 'não'}",
                       "- Alinhamentos numéricos para inspeção"]
            linhas.extend(f"  - {a['consulta']} → {a['passagem']} · {a['score']:.4f}"
                          for a in multi["alinhamentos"])
        if ctx := r.get("contexto"):
            linhas.append(f"- Contexto exibido · {ctx['inicio']}–{ctx['fim']} · linha {ctx['linha']}")
        ev = r.get("evidencia", {})
        if ev.get("estado") == "verificado":
            caminho, a, b = intervalo_resultado(r)
            linha = (r.get("multivetores", {}).get("janela") or ev).get("linha", ev["linha"])
            linhas.append(f"- Fonte · {caminho} · {a}–{b} · linha {linha}")
            sobrepostos = []
            for j, outro in enumerate(self.itens):
                e = outro.get("evidencia", {})
                intervalo = intervalo_resultado(outro)
                if (j != i and intervalo and intervalo[0] == caminho
                        and max(a, intervalo[1]) < min(b, intervalo[2])
                        and (a, b) != intervalo[1:]):
                    sobrepostos.append(j + 1)
            if sobrepostos:
                linhas.append("- Sobreposição com resultados " + ", ".join(map(str, sobrepostos[:12]))
                              + " · seleção independente")
        for canal, outro in r.get("recortes_adicionais", {}).items():
            linhas.extend(["", f"### Recorte adicional · {METODOS.get(canal, canal)}", "",
                           "A marcação usa o recorte principal acima.", "",
                           *("    " + linha for linha in outro["texto"].splitlines())])
        return "\n".join(linhas)

    def atualizar_resumo(self):
        indices = self.todos_por_metodo[self.metodo_ativo]
        d = self.estado
        perfil = (
            "Textual"
            if d["busca"] == "palavras"
            else f"{d['busca']} · {d['modalidade']} · {d['embedding']}"
        )
        unidade = d.get("escala", "trechos")
        quantidade = len(indices)
        if unidade == "documentos":
            quantidade = len({self.chave_grupo(i) for i in indices})
        if d["sem_vetores"]:
            perfil += " · sem resultados semânticos"
        if d.get("erro_multivetores"):
            perfil += "\nMultivetores indisponíveis · " + d["erro_multivetores"]
        filtro = " · só originais verificados" if self.filtro else ""
        origem = " · A abrir ficha de origem" if d["origem"] else ""
        aviso = ("\nAviso · Há resultados por substring SQL, sem BM25."
                 if any(self.itens[i].get("recuperacao_lexical") == "like_legado"
                        for i in indices) else "")
        consulta = d["consulta"]
        if consulta != d["pergunta"]:
            consulta = d["pergunta"] + "\nBusca · " + consulta
        self.query_one("#estado", Static).update(
            f"{consulta}\n{perfil} · {NATUREZAS.get(d.get('natureza', 'todas'))}\n"
            f"{METODOS.get(self.metodo_ativo, self.metodo_ativo)} · {quantidade} {unidade} nesta aba · "
            f"{d['verificados']} originais verificados no total · {len(d['selecionados'])} marcados{filtro}{origem}{aviso}"
        )
        for botao in self.query("#abas-metodos Button"):
            botao.set_class(botao.id == "aba_" + self.metodo_ativo, "ativo")

    def action_resultados(self):
        if not self.estado:
            return
        if self.estado.get("compacta"):
            self.action_refazer()
            return
        base = ("palavras", "conceitual", "hibrida")
        comparar = len(self.estado.get("metodos", [])) > 1
        colunas = (self.size.width >= 105 and self.metodo_ativo in base
                   and set(base).issubset(self.estado.get("metodos", [])))
        metodos = base if colunas else (self.metodo_ativo,)
        self.todos_por_metodo = {m: [] for m in metodos}
        for i, r in enumerate(self.itens):
            m = metodo_resultado(r, self.estado) if comparar else self.metodo_ativo
            if m in self.todos_por_metodo and (not self.filtro or confirmado(r)):
                self.todos_por_metodo[m].append(i)
        self.grupos.clear()
        self.indices_colunas = {m: self.agrupar(ids) for m, ids in self.todos_por_metodo.items()}
        self.indices = self.indices_colunas[self.metodo_ativo]
        arvore = "→ expandir   ← recolher   " if self.estado.get("escala") != "passagens" else ""
        self.mostrar("resultados", "",
                     f"V filtro   1/2/3/4 método   Tab coluna   {arvore}Enter ler   "
                     "Espaço marcar   G gerar   I pedido   E editar")
        self.colunas_ativas = colunas
        self.query_one("#lista").display = not colunas
        self.query_one("#colunas").display = colunas
        self.atualizar_resumo()
        for m, indices in self.indices_colunas.items():
            lista = self.query_one("#col_" + m if colunas else "#lista", OptionList)
            anterior = lista.highlighted
            lista.clear_options().add_options(self.linha(i) for i in indices)
            if indices:
                alvo = self.pos if m == self.metodo_ativo else -1
                lista.highlighted = (indices.index(alvo) if alvo in indices else
                                     min(anterior or 0, len(indices) - 1) if m != self.metodo_ativo else 0)
        lista = self.lista_ativa()
        self.pos = self.indices[lista.highlighted or 0] if self.indices else -1
        lista.focus()
        self.call_after_refresh(lista.scroll_to_highlight)

    def mudar_metodo(self, metodo):
        if self.tela not in ("resultados", "trecho") or metodo not in self.estado.get("metodos", []):
            return
        self.metodo_ativo = metodo
        self.pos = -1
        self.action_resultados()

    def action_metodo(self, metodo):
        self.mudar_metodo(metodo)

    def on_option_list_option_highlighted(self, event):
        if self.tela == "resultados" and self.colunas_ativas:
            if not event.option_list.has_focus:
                return
            self.ativar_coluna(event.option_list.id.removeprefix("col_"))
        if self.tela == "resultados" and event.option_index < len(self.indices):
            self.pos = self.indices[event.option_index]

    def on_descendant_focus(self, event):
        if self.tela == "resultados" and self.colunas_ativas and event.widget.id:
            if event.widget.id.startswith("col_"):
                self.ativar_coluna(event.widget.id[4:])

    def on_resize(self):
        # O Textual atualiza App.size depois de entregar o evento de resize.
        if self.tela == "resultados":
            self.call_later(self.atualizar_largura)

    def atualizar_largura(self):
        if self.tela == "resultados":
            self.action_resultados()

    def action_filtrar(self):
        if self.tela == "resultados":
            if not self.estado["verificados"]:
                self.notify("Não há originais verificados nesta busca.")
                return
            self.filtro = not self.filtro
            self.action_resultados()

    def action_marcar(self):
        if self.tela not in ("resultados", "trecho") or self.pos not in self.indices:
            return
        if isinstance(self.pos, tuple):
            self.action_expandir(True)
            self.notify("Escolha uma passagem para marcar.")
            return
        ids = set(self.estado["selecionados"])
        ev = self.itens[self.pos].get("evidencia", {})
        chave = intervalo_resultado(self.itens[self.pos])
        iguais = {i + 1 for i, r in enumerate(self.itens)
                  if ev.get("estado") == "verificado" and r.get("evidencia", {}).get("estado") == "verificado"
                  and intervalo_resultado(r) == chave} or {self.pos + 1}
        if ids.intersection(iguais):
            ids.difference_update(iguais)
        else:
            ids.update(iguais)
        self.estado["selecionados"] = sorted(ids)
        self.arquivo.salvar(self.estado)
        if self.tela == "resultados":
            listas = ([(self.query_one("#col_" + m, OptionList), indices)
                       for m, indices in self.indices_colunas.items()] if self.colunas_ativas
                      else [(self.lista_ativa(), self.indices)])
            for lista, indices in listas:
                for j, i in enumerate(indices):
                    membros, n = self.grupos[i]
                    if ((n and i + 1 in iguais)
                            or (n <= 1 and any(k + 1 in iguais for k in membros))):
                        lista.replace_option_prompt_at_index(j, self.linha(i))
            self.atualizar_resumo()
        else:
            self.notify("Selecionado" if self.pos + 1 in ids else "Desmarcado")

    def on_option_list_option_selected(self, event):
        j = event.option_index
        if self.tela == "inicio":
            if not j:
                self.action_nova()
            else:
                try:
                    self.abrir(self.arquivo.abrir(self.historico[j - 1]["id"]))
                except (OSError, ValueError, KeyError) as erro:
                    self.notify(f"Não foi possível retomar a busca. {erro}", severity="error")
        elif self.tela == "resultados":
            self.pos = self.indices[j]
            if isinstance(self.pos, tuple):
                self.action_expandir(self.pos not in self.expandidos)
                return
            r = self.itens[self.pos]
            ev = r["evidencia"]
            nota = rotulo_passagem(r)
            if ev["estado"] == "verificado":
                nota += f" · linha {r.get('contexto', ev)['linha']}"
            else:
                nota += " · " + ev.get("motivo", "Origem não confirmada")
            self.pagina(
                "trecho",
                f"Resultado {self.pos + 1} · {r.get('modo_busca', 'multivetores')} · {formatar_pontuacoes(r)}",
                "Espaço marcar/desmarcar   Esc lista",
                f"## {por_autor(r)}\n\n{referencia(r)}\n\n**{nota}**\n\n{passagem_destacada(r)}"
                + "\n\n### Ranking e proveniência\n\n" + self.detalhes_resultado(self.pos),
            )
        elif self.tela == "fichas":
            self.ver_ficha(self.estado["fichas"][j])
        elif self.tela == "antigas":
            texto = self.arquivo.antigas()[j].read_text(encoding="utf-8")
            corpo, extras = renderizar(texto)
            corpo += "".join(f"\n\n## {titulo}\n\n{conteudo}" for titulo, conteudo in extras)
            self.pagina("antiga", "Ficha antiga", "Esc voltar ao arquivo", corpo)
        elif self.tela == "detalhes":
            self.abrir_detalhe(j)
        elif self.tela == "perguntas":
            self.abrir_pergunta(j)

    def action_rever(self):
        if self.tela not in ("resultados", "trecho", "selecao", "espera"):
            return
        d = self.estado
        if not d["selecionados"]:
            self.notify("Marque uma passagem com Espaço.")
            return
        partes = []
        for i in d["selecionados"]:
            r = self.itens[i - 1]
            status = rotulo_passagem(r)
            partes.append(f"### {i} · {por_autor(r)}\n\n{referencia(r)}\n\n**{status}**\n\n{passagem(r)}")
        originais = sum(confirmado(self.itens[i - 1]) for i in d["selecionados"])
        modelo = "Ollama local" if d["gerador"] == "ollama" else "OpenAI · envio externo"
        tamanho = (
            "originais integrais" if d["integrais"] else "excertos de até 1.400 / 1.600 caracteres"
        )
        self.pagina(
            "selecao",
            f"{len(partes)} na seleção · {originais} originais verificados · {modelo} · {d['modelo']}\n"
            f"O modelo receberá {tamanho}.",
            "E editar   I ver pedidos   G gerar ficha   Esc voltar",
            "# " + d["pergunta"] + "\n\n" + "\n\n".join(partes),
        )

    def action_editar(self):
        if self.tela in ("selecao", "resultados", "trecho"):

            def salvar(d):
                if d:
                    self.estado.update(d)
                    self.arquivo.salvar(self.estado)
                    if self.tela == "selecao":
                        self.action_rever()
                    else:
                        self.action_resultados()

            self.push_screen(Formulario(True, self.estado), salvar)

    def action_pedidos(self):
        if self.tela in ("selecao", "resultados", "trecho"):
            if not self.estado.get("selecionados"):
                self.notify("Marque uma passagem com Espaço.")
                return
            self.origem_pedidos = self.tela

            def exibir(resultado):
                _, pedidos = resultado
                self.pagina(
                    "pedidos",
                    "Prévia · nenhum modelo chamado",
                    "Esc voltar",
                    "\n\n".join(f"# Pedido {i}\n\n{p}" for i, p in enumerate(pedidos, 1)),
                    "painel",
                )

            self.processar(
                "Conferindo as passagens…", lambda: self.arquivo.preparar(self.estado), exibir
            )

    def action_gerar(self):
        if self.tela not in ("resultados", "trecho", "selecao"):
            return
        if not self.estado.get("selecionados"):
            self.notify("Marque uma passagem com Espaço.")
            return

        def confirmar(escolha):
            if escolha is None:
                return

            def gerar(aceite):
                if not aceite:
                    return
                def tarefa():
                    if escolha == "separadas":
                        return self.arquivo.gerar_separadas(self.estado)
                    if escolha == "conjunta":
                        return self.arquivo.gerar(self.estado)
                    return self.arquivo.gerar(self.estado, escolha)
                self.processar("Verificando a seleção e gerando a ficha…", tarefa, self.ver_ficha)

            self.push_screen(ConfirmarGeracao(self.estado, self.itens, escolha), gerar)

        metodos = self.estado.get("metodos", [])
        if self.tela == "selecao" and len(metodos) > 1:
            presentes = {metodo_resultado(self.itens[i - 1], self.estado)
                         for i in self.estado["selecionados"]}
            self.push_screen(EscolhaGeracao([m for m in metodos if m in presentes]), confirmar)
        else:
            confirmar("conjunta")

    def action_fichas(self):
        if not self.estado:
            return
        if not self.estado["fichas"]:
            self.notify("Ainda não há fichas nesta busca.")
            return
        self.lista(
            "fichas",
            self.estado["pergunta"],
            "Enter ler ficha   Esc voltar" if self.estado.get("compacta") else "Enter ler ficha   R resultados",
            [
                f"{i} · {r['pergunta']}\n    {r['modelo']} · posições {r['posicoes']}"
                for i, r in enumerate(self.estado["fichas"], 1)
            ],
        )

    def action_antigas(self):
        arquivos = self.arquivo.antigas()
        if not arquivos:
            self.notify("Nenhuma ficha antiga disponível.")
            return
        self.lista("antigas", "Fichas antigas", "Enter ler   Esc voltar",
                   [p.stem for p in arquivos])

    def ver_ficha(self, registro):
        self.registro = registro
        try:
            texto = self.arquivo.documento(self.estado, registro)
        except (OSError, ValueError) as erro:
            self.action_inicio()
            self.notify(f"Não foi possível abrir a ficha. {erro}", severity="error")
            return
        corpo, self.extras = renderizar(texto)
        corpo, self.questoes = ligar_perguntas(corpo)
        self.pagina(
            "ficha",
            f"Ficha guardada · {registro['modelo']} · posições {registro['posicoes']}",
            "Clique numa pergunta ou use P   D detalhes   T refazer busca   F fichas   Esc voltar"
            + ("" if self.estado.get("compacta") else "   R resultados"),
            corpo,
        )

    def action_detalhes(self):
        if self.tela == "ficha" and self.extras:
            self.lista(
                "detalhes",
                "Passagens e proveniência",
                "Enter ler   Esc voltar",
                [f"{i} · {titulo}" for i, (titulo, _) in enumerate(self.extras, 1)],
            )

    def abrir_detalhe(self, i):
        titulo, conteudo = self.extras[i]
        self.pagina("detalhe", titulo, "Esc voltar à ficha", conteudo, "painel")

    def abrir_pergunta(self, indice):
        if 0 <= indice < len(self.questoes):
            origem = {"busca": self.estado["id"], "ficha": self.registro["id"]}
            self.action_nova(self.questoes[indice], origem)

    def on_markdown_link_clicked(self, event):
        if self.tela == "ficha" and re.fullmatch(r"pergunta-[1-9][0-9]{0,5}", event.href):
            self.abrir_pergunta(int(event.href.split("-")[1]) - 1)
            return
        if self.tela == "ficha" and re.fullmatch(r"interno-\d+", event.href):
            i = int(event.href.split("-")[1]) - 1
            if 0 <= i < len(self.extras):
                self.abrir_detalhe(i)
        elif self.tela == "ficha" and re.fullmatch(r"#trecho-\d+", event.href):
            self.query_one("#pagina Markdown", Markdown).goto_anchor(event.href[1:])

    def action_perguntas(self):
        if self.tela in ("ficha", "espera"):
            if not self.questoes:
                self.notify("Esta ficha não tem perguntas identificáveis.")
                return
            self.lista(
                "perguntas",
                "Escolha uma pergunta para iniciar outra busca",
                "Enter rever pergunta antes de buscar   Esc voltar",
                self.questoes,
            )

    def action_anterior(self):
        if self.tela != "inicio" and self.estado and self.estado["origem"]:
            origem = self.estado["origem"]
            try:
                resultado = self.arquivo.abrir(origem["busca"])
                ficha = next(r for r in resultado[0]["fichas"] if r["id"] == origem["ficha"])
            except (OSError, ValueError, KeyError, StopIteration):
                self.notify("Ficha de origem indisponível.", severity="error")
                return
            self.abrir(resultado)
            if not self.estado.get("compacta") or self.registro["id"] != ficha["id"]:
                self.ver_ficha(ficha)

    def action_voltar(self):
        if self.ocupado and self.cancelar_busca is not None:
            self.cancelar_busca.set()
            self.notify("Cancelamento solicitado.")
            return
        if self.tela == "antiga":
            self.action_antigas()
        elif self.tela == "antigas":
            self.action_inicio()
        elif self.tela == "inicio":
            self.exit()
        elif self.tela == "pedidos":
            if getattr(self, "origem_pedidos", "selecao") == "selecao":
                self.tela = "selecao"
                self.action_rever()
            else:
                self.action_resultados()
        elif self.tela in ("detalhe", "detalhes", "perguntas"):
            self.ver_ficha(self.registro)
        elif self.estado and self.estado.get("compacta"):
            self.action_inicio()
        elif self.tela == "resultados":
            self.action_inicio()
        else:
            self.action_resultados()

    def action_sair(self):
        self.exit()


if __name__ == "__main__":
    Leitor().run()
