"""Interação do Digerir com a Toca, sem executar serviços em segundo plano."""
from pathlib import Path

from rich.markup import escape

import percurso as p


def mostrar(ui, texto):
    ui.console.print(str(texto), markup=False, highlight=False)
    ui.pausar()


MESES = ("Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
         "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro")


def selecionar(ui, eventos, titulo):
    itens = [f"{e.dia or 'sem data':10}  {e.tipo:12}  {' '.join(e.titulo.split())[:120]}" for e in eventos]
    i = escolher_linha(ui, titulo, itens)
    return eventos[i] if i is not None else None


def escolher_linha(ui, titulo, itens, inicial=0):
    if not itens:
        mostrar(ui, "Sem registros nesse recorte.")
        return None
    i = ui.selecionar_com_setas(titulo, itens, inicial=inicial)
    if i == -1:
        ui.console.print(titulo, markup=False)
        for n, item in enumerate(itens, 1):
            ui.console.print(f"{n}  {item}", markup=False)
        valor = ui.perguntar("Número ou Enter para voltar")
        i = int(valor) - 1 if valor.isdecimal() and 1 <= int(valor) <= len(itens) else None
    return i


def percorrer(ui, lista, todos, marcados):
    grupos = {}
    for e in lista:
        grupos.setdefault(e.dia[:7], []).append(e)
    meses = sorted(grupos, reverse=True)
    posicoes = {}
    mes = 0
    while True:
        rotulos = []
        nomes = []
        for chave in meses:
            nome = f"{MESES[int(chave[5:]) - 1]} de {chave[:4]}" if chave else "Sem data"
            nomes.append(nome)
            eventos = grupos[chave]
            n = len(eventos)
            m = sum(e.id in marcados for e in eventos)
            total = "1 registro" if n == 1 else f"{n} registros"
            rotulos.append(f"{nome:20}  {total:14}" + (f"  ✓ {m}" if m else ""))
        total = "1 registro" if len(lista) == 1 else f"{len(lista)} registros"
        mes = escolher_linha(ui, f"Percurso por mês · {total} · ✓ marcados", rotulos, mes)
        if mes is None:
            return
        chave = meses[mes]
        eventos = grupos[chave]
        while True:
            linhas = [f"{'✓' if e.id in marcados else ' '}  {e.dia[8:] or '—'}  "
                      f"{e.tipo:12}  {' '.join(e.titulo.split())[:120]}" for e in eventos]
            i = escolher_linha(ui, f"{nomes[mes]} · Dia / Registro / Título · Esc para meses",
                               linhas, posicoes.get(chave, 0))
            if i is None:
                break
            posicoes[chave] = i
            acao(ui, eventos[i], todos, marcados)


def refletir(ui, eventos):
    questao = ui.perguntar("Que pergunta você quer fazer a esses registros?")
    if not questao:
        return
    prompt = p.pedido(eventos, questao)
    import digerir
    provedor = ui.escolher("Modelo", {"1": "Ollama local", "2": "OpenAI externa", "0": "Voltar"}, "1")
    if provedor == "0":
        return
    provedor = "ollama" if provedor == "1" else "openai"
    modelo = ui.perguntar("Modelo", ui.modelo_padrao_etapa("digerir", provedor))
    ui.console.print(prompt, markup=False, highlight=False)
    if not ui.confirmar(f"Enviar a pergunta e os trechos acima para {provedor}?"):
        return
    if provedor == "openai":
        digerir.carregar_env_local()
    resposta = digerir.chamar_modelo(prompt, provedor, modelo, operacao="digerir.percurso")
    if not resposta:
        mostrar(ui, "Sem resposta. Nenhuma reflexão gravada.")
        return
    fontes = "\n".join(f"[E{i}] {e.dia} · {e.titulo} · {e.referencia}" for i, e in enumerate(eventos, 1))
    corpo = f"{resposta}\n\n## Registros consultados\n\n{fontes}"
    ui.console.print(corpo, markup=False)
    if ui.confirmar("Guardar interpretação em fichas/digerir/?"):
        mostrar(ui, p.registrar("Interpretação", questao, corpo, eventos, autor=f"{provedor}/{modelo}"))


def responder(ui, eventos):
    pergunta = p.perguntas(eventos)
    texto = ui.perguntar(escape(pergunta))
    if texto:
        titulo = ui.perguntar("Título ou palavras-chave", texto[:70])
        mostrar(ui, p.registrar("Reflexão", titulo, f"{pergunta}\n\n{texto}", eventos))


def acao(ui, evento, todos, marcados):
    opcoes = {"l": "Ler registro", "m": "Marcar ou desmarcar", "r": "Responder",
              "f": "Farejar a partir daqui", "v": "Ver registros vinculados", "0": "Voltar"}
    origem = Path(evento.referencia)
    if evento.tipo in {"Registro", "Aprovação", "Obra"} and not evento.texto and origem.is_file():
        opcoes["o"] = "Roer este original"
    escolha = ui.escolher(escape(f"{evento.dia} · {evento.titulo}\n{evento.evidencia}\n"
                                f"{evento.autoria}\n{evento.referencia}"), opcoes, "l")
    if escolha == "l":
        with ui.console.pager():
            ui.console.print(evento.ler(), markup=False, highlight=False)
    elif escolha == "m":
        if evento.id in marcados:
            del marcados[evento.id]
        elif len(marcados) < 12:
            marcados[evento.id] = evento
        else:
            mostrar(ui, "Limite de 12 registros por reflexão.")
    elif escolha == "r":
        responder(ui, [evento])
    elif escolha == "v":
        relacionados = p.relacionados(todos, evento)
        outro = selecionar(ui, relacionados, "Registros vinculados")
        if outro:
            mostrar(ui, outro.ler())
    elif escolha == "f":
        from leitor_farejar import Leitor
        Leitor(pergunta_inicial=evento.consulta or evento.titulo).run()
    elif escolha == "o":
        ui.menu_roer(origem)


def recorte(todos, termo, inicio, fim, detalhar):
    lista = p.filtrar(todos, termo, inicio, fim)
    if detalhar:
        return lista
    return [e for e in lista if e.tipo not in ("Obra", "Aprovação")]


def navegar(ui):
    marcados = {}
    detalhar = False
    termo = inicio = fim = ""
    todos = None
    while True:
        try:
            ui.cabecalho("DIGERIR")
            if todos is None:
                todos = p.percurso()
            lista = recorte(todos, termo, inicio, fim, detalhar)
            selecao = list(marcados.values())
            resumo = " · ".join(e.titulo[:32] for e in selecao)
            opcoes = {"1": "Percorrer registros por mês", "2": "Filtrar por período e termo",
                      "0": "Voltar"}
            opcoes["t"] = ("Ocultar" if detalhar else "Mostrar") + " datas técnicas e aprovações"
            if selecao:
                opcoes.update({"r": "Responder aos marcados", "d": "Refletir com modelo sobre os marcados",
                               "c": "Preparar e-mail local (.eml)", "x": "Limpar marcações"})
            cab = (f"Percurso · {len(lista)} registros · {inicio or 'início'} a {fim or 'hoje'} · {termo}\n"
                   f"Marcados ({len(selecao)}) · {resumo}")
            escolha = ui.escolher(escape(cab), opcoes, "1")
            if escolha == "0":
                return
            if escolha == "2":
                a = ui.perguntar("De AAAA-MM-DD · vazio para limpar")
                b = ui.perguntar("Até AAAA-MM-DD · vazio para limpar")
                if any(v and p.dia(v) != v for v in (a, b)) or (a and b and a > b):
                    raise ValueError("Intervalo inválido.")
                inicio, fim = a, b
                termo = ui.perguntar("Termo, título ou tipo · vazio para todos")
                lista = recorte(todos, termo, inicio, fim, detalhar)
            if escolha in {"1", "2"}:
                percorrer(ui, lista, todos, marcados)
            elif escolha == "r":
                responder(ui, selecao)
            elif escolha == "d":
                refletir(ui, selecao)
            elif escolha == "c":
                mostrar(ui, p.correspondencia(selecao))
            elif escolha == "t":
                detalhar = not detalhar
            elif escolha == "x":
                marcados.clear()
            if escolha in {"1", "2", "d", "r"}:
                todos = None
        except (ValueError, OSError, RuntimeError) as erro:
            mostrar(ui, f"Percurso indisponível · {erro}")
            if todos is None:
                return


def linhas_previa(evidencias):
    """Renderiza apenas os trechos efetivamente selecionados, sem reler arquivos."""
    from rich.text import Text
    for i, ev in enumerate(evidencias, 1):
        e = ev.evento
        mes = f"{MESES[int(e.dia[5:7])-1]} de {e.dia[:4]}"
        nome = " ".join(e.titulo.split())
        if not nome.strip(" —-") and e.tipo == "Pesquisa":
            nome = Path(e.referencia).stem.replace("-", " ")
        n = len(ev.repeticoes) + 1
        tipo = e.tipo if n == 1 else f"{n} buscas"
        rotulo = f"E{i}  ·  {e.dia[8:]}  ·  {tipo}\n{nome[:85]}"
        texto = Text()
        texto.append(f"E{i} de {len(evidencias)}   ·   {e.dia}   ·   {tipo}\n", style="bold #efbd87")
        texto.append(nome + "\n", style="bold")
        texto.append(f"{e.autoria}  ·  {e.evidencia}\n", style="#91d6c6")
        if ev.secao:
            texto.append(ev.secao + "\n", style="italic")
        texto.append("\n" + ev.trecho.strip())
        for r in ev.repeticoes:
            texto.append(f"\n\nOutra consulta · {r.dia}\n", style="bold #efbd87")
            texto.append(r.texto.strip())
        yield mes, rotulo, texto


def tela_previa(cabecalho, linhas, pedido):
    from textual.app import App
    from textual.containers import Horizontal, VerticalScroll
    from textual.widgets import OptionList, Static
    from textual.widgets.option_list import Option
    from rich.text import Text

    class Previa(App):
        CSS = """
        Screen { background: #141d22; color: #ece5d6; }
        #cab { height: auto; max-height: 5; padding: 0 2; background: #263638; color: #91d6c6; }
        #indice { width: 35%; background: #19262b; border: none; padding: 0 1; }
        #indice > .option-list--option-disabled { color: #efbd87; text-style: bold; }
        #indice > .option-list--option-highlighted { background: #345256; color: white; }
        #leitura { width: 1fr; padding: 1 2; }
        #ajuda { height: auto; background: #314143; color: #ffdbad; padding: 0 1; }
        """
        BINDINGS = [("escape,q", "cancelar"), ("g", "continuar"), ("p", "pedido"),
                    ("enter", "alternar")]
        resultado = False
        completo = False

        def compose(self):
            yield Static(cabecalho, id="cab", markup=False)
            with Horizontal():
                itens = []
                anterior = None
                for i, (mes, rotulo, _) in enumerate(linhas):
                    if mes != anterior:
                        itens.append(Option(Text(mes), disabled=True))
                        anterior = mes
                    itens.append(Option(Text(rotulo), id=str(i)))
                yield OptionList(*itens, id="indice")
                with VerticalScroll(id="leitura"):
                    yield Static(linhas[0][2], id="texto", markup=False)
            yield Static("↑↓ navegar   Tab lista/leitura   P ver ou ocultar pedido completo   "
                         "G continuar para confirmação   Esc cancelar", id="ajuda", markup=False)

        def on_mount(self):
            indice = self.query_one(OptionList)
            indice.highlighted = 1
            indice.focus()

        def exibir(self, conteudo):
            self.query_one("#texto", Static).update(conteudo)
            self.query_one("#leitura").scroll_home(animate=False)

        def on_option_list_option_highlighted(self, event):
            if event.option.id is not None and not self.completo:
                self.exibir(linhas[int(event.option.id)][2])

        def on_option_list_option_selected(self, event):
            self.query_one("#leitura").focus()

        def action_alternar(self):
            self.query_one(OptionList).focus()

        def action_pedido(self):
            self.completo = not self.completo
            indice = self.query_one(OptionList)
            indice.display = not self.completo
            if self.completo:
                self.exibir(Text(pedido))
                self.query_one("#leitura").focus()
            else:
                i = indice.get_option_at_index(indice.highlighted or 1).id
                self.exibir(linhas[int(i or 0)][2])
                indice.focus()

        def action_cancelar(self):
            self.exit()

        def action_continuar(self):
            self.resultado = True
            self.exit()

    return Previa()


def previa(ui, questao, periodo, evidencias, pedido):
    import interface_toca as interface
    linhas = list(linhas_previa(evidencias))
    cab = (f"Prévia da digestão   ·   {questao}\n{periodo}   ·   {len(linhas)} evidências"
           "   ·   Nada foi enviado ao Terra")
    if interface.ativa():
        resultado = interface._executar(lambda: tela_previa(cab, linhas, pedido))
        if resultado is not interface.INDISPONIVEL:
            return resultado
    ui.console.print(cab, markup=False)
    for mes, _, texto in linhas:
        ui.console.print(mes, style="bold")
        ui.console.print(texto)
    if ui.confirmar("Ver também o pedido técnico completo?"):
        ui.console.print(pedido, markup=False, highlight=False)
    return True


def digerir_questao(ui):
    import sqlite3
    import digerir
    import digestao_temporal as dt

    questao = ui.perguntar("Que questão deseja revisitar?").strip()
    if not questao:
        return
    inicio = ui.perguntar("De AAAA-MM-DD · vazio desde o início")
    fim = ui.perguntar("Até AAAA-MM-DD · vazio até o último registro")
    periodo = f"{inicio or 'início'} a {fim or 'último registro'}"
    try:
        evidencias = dt.recuperar(p.percurso(), questao, inicio, fim)
        if not evidencias:
            mostrar(ui, "Sem correspondências lexicais no período. Nenhuma consulta ao Terra.")
            return
        pedido = dt.preparar(evidencias, questao, periodo)
        if not previa(ui, questao, periodo, evidencias, pedido):
            return
        meses = len({ev.evento.dia[:7] for ev in evidencias})
        modelo = digerir.MODELO_TERRA
        if not ui.confirmar(f"Enviar a questão e {len(evidencias)} evidências de {meses} mês(es) "
                            f"à OpenAI ({modelo})?"):
            return
        digerir.carregar_env_local()
        resposta = digerir.chamar_modelo(pedido, "openai", modelo, operacao="digerir.temporal")
        if not resposta:
            mostrar(ui, "O Terra não retornou uma digestão. Nada foi gravado.")
            return
        ui.console.print(resposta, markup=False, highlight=False)
        corpo = dt.montar(resposta, evidencias, periodo)
        if ui.confirmar("Guardar digestão e trechos em fichas/digerir/?"):
            mostrar(ui, p.registrar("Hipótese temporal", questao, corpo, dt.registros_selecionados(evidencias),
                                    autor=f"openai/{modelo}"))
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as erro:
        mostrar(ui, f"Não foi possível concluir a digestão · {erro}")
