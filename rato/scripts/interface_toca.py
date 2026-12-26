"""Interface Textual das perguntas do Toca, com a mesma aparência do leitor do Farejar.

Cada pergunta (menu, texto, sim/não, seleção de arquivo) abre uma tela Textual
curta e devolve o valor. Fora de um terminal interativo, ou se o Textual falhar,
``ativa()`` é falso e o Toca usa as perguntas simples em Rich.
"""

from __future__ import annotations

import os
import sys
from typing import Optional

from rich.text import Text

SECAO = ""
_falhou = False
INDISPONIVEL = NotImplemented

CSS = """
Screen { background: #141d22; color: #ece5d6; }
#marca { height: 1; background: #263638; color: #efbd87; text-style: bold; padding: 0 2; }
#arte { height: auto; color: #6fbf73; padding: 0 2; }
#estado { height: auto; padding: 1 2; color: #91d6c6; background: #213032; }
OptionList { height: 1fr; border: none; padding: 0 1; background: #141d22; scrollbar-size: 1 1; }
OptionList > .option-list--option-highlighted { background: #314a50; color: #ffffff; }
Input { margin: 1 2; background: #213032; border: round #91d6c6; color: #ece5d6; }
#ajuda { height: auto; padding: 0 1; background: #314143; color: #ffdbad; }
"""


def ativa() -> bool:
    if _falhou or os.environ.get("RATO_TOCA_SIMPLES"):
        return False
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return False
    try:
        import textual  # noqa: F401
    except ImportError:
        return False
    return True


def definir_secao(titulo: Optional[str]) -> None:
    global SECAO
    SECAO = (titulo or "").strip()


def _limpo(texto: str) -> str:
    try:
        return Text.from_markup(texto).plain
    except Exception:
        return texto


def _marca() -> str:
    base = "T O C A"
    return f"{base}    /    {' '.join(_limpo(SECAO).upper())}" if SECAO else base


def _executar(fabrica):
    """Roda a tela; qualquer falha da interface desativa o modo Textual."""
    global _falhou
    try:
        app = fabrica()
        app.run()
        return app.resultado
    except Exception:
        _falhou = True
        return INDISPONIVEL


def _base():
    from textual.app import App
    return App


def _montar(tipo: str, titulo: str, **dados):
    from textual.binding import Binding
    from textual.widgets import Input, OptionList, Static
    from textual.widgets.option_list import Option

    class Tela(_base()):
        TITLE = "Toca"
        BINDINGS = [Binding("escape", "cancelar", priority=True),
                    Binding("ctrl+c", "interromper", priority=True)]

        def __init__(self):
            super().__init__()
            self.resultado = None
            self.interrompido = False
            self.itens = dados.get("itens", [])

        def compose(self):
            yield Static(_marca(), id="marca")
            if dados.get("arte"):
                yield Static(Text(dados["arte"].strip("\n")), id="arte", markup=False)
            yield Static(_limpo(titulo), id="estado", markup=False)
            if tipo == "texto":
                yield Input(dados.get("padrao") or "", id="entrada")
            else:
                yield OptionList(*[Option(_limpo(i["etiqueta"]), id=str(n))
                                   for n, i in enumerate(self.itens)], id="lista", markup=False)
            ajuda = {"texto": "Enter confirmar   Esc voltar",
                     "sim": "S sim   N não   Enter padrão   Esc não"}.get(
                tipo, "↑↓ mover   Enter escolher   Esc voltar")
            yield Static(ajuda, id="ajuda", markup=False)

        def _ajustar_arte(self):
            if dados.get("arte"):
                linhas = dados["arte"].strip("\n").count("\n") + 1
                necessario = linhas + len(self.itens) + 8
                self.query_one("#arte").display = self.size.height >= necessario

        def on_resize(self, evento):
            self._ajustar_arte()

        def on_mount(self):
            self.theme = "textual-dark"
            self._ajustar_arte()
            if tipo == "texto":
                entrada = self.query_one(Input)
                entrada.focus()
                entrada.cursor_position = len(entrada.value)
                return
            lista = self.query_one(OptionList)
            lista.focus()
            padrao = dados.get("padrao")
            for n, i in enumerate(self.itens):
                if i["valor"] == padrao:
                    lista.highlighted = n
                    break
            else:
                lista.highlighted = 0

        def on_input_submitted(self, evento):
            self.resultado = evento.value
            self.exit()

        def on_option_list_option_selected(self, evento):
            self.resultado = self.itens[int(evento.option.id)]["valor"]
            self.exit()

        def on_key(self, evento):
            if tipo == "texto" or not evento.character:
                return
            tecla = evento.character.lower()
            for i in self.itens:
                if i.get("atalho") and i["atalho"].lower() == tecla:
                    self.resultado = i["valor"]
                    evento.stop()
                    self.exit()
                    return

        def action_cancelar(self):
            self.resultado = dados.get("cancelar")
            self.exit()

        def action_interromper(self):
            self.interrompido = True
            self.exit()

    Tela.CSS = CSS
    return Tela


def _rodar(tipo: str, titulo: str, **dados):
    def fabrica():
        return _montar(tipo, titulo, **dados)()

    holder = {}

    def fab():
        app = fabrica()
        holder["app"] = app
        return app

    valor = _executar(fab)
    app = holder.get("app")
    if valor is not INDISPONIVEL and app is not None and app.interrompido:
        raise KeyboardInterrupt
    return valor


def escolher(titulo: str, itens: list[dict], padrao, cancelar=None, arte: Optional[str] = None):
    """itens: dicionários com valor, etiqueta e atalho opcional."""
    return _rodar("lista", titulo, itens=itens, padrao=padrao, cancelar=cancelar, arte=arte)


def texto(titulo: str, padrao: Optional[str] = None):
    return _rodar("texto", titulo, padrao=padrao)


def sim_nao(titulo: str, padrao: bool):
    itens = [{"valor": True, "etiqueta": "S  Sim", "atalho": "s"},
             {"valor": False, "etiqueta": "N  Não", "atalho": "n"}]
    return _rodar("lista", titulo, itens=itens, padrao=padrao, cancelar=False)


def selecionar(titulo: str, rotulos: list[str], inicial: int = 0):
    itens = [{"valor": n, "etiqueta": r} for n, r in enumerate(rotulos)]
    return _rodar("lista", titulo, itens=itens, padrao=inicial, cancelar=None)
