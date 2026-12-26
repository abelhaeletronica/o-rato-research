import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dialogo_digerir as d


class Sala(d.Sala):
    def __init__(self):
        self.itens = []

    def verificar(self):
        return True

    def ler(self):
        return self.itens.copy()

    def publicar(self, corpo):
        i = len(self.itens)+1
        data = f"2026-12-21T11:00:{i:02}Z"
        self.itens.append(dict(id=i, body=corpo, user=dict(login="autor", id=d.CONTA),
                               created_at=data, updated_at=data, html_url=d.URL+f"#issuecomment-{i}"))
        return self.itens[-1]


class TestDialogo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.sala = Sala()
        evento = d.p.Evento("x", "2026-05-30", "Pesquisa", "Gesto", "literal", "data", "Autor", "Gesto criador")
        self.busca = patch.object(d.p, "percurso", return_value=[evento])
        self.percurso = self.busca.start()
        self.addCleanup(self.busca.stop)
        modelo = patch.object(d, "gerar", return_value="Hipótese [E1]")
        self.gerar = modelo.start()
        self.addCleanup(modelo.stop)

    def executar(self):
        return d.executar(self.sala, self.base, self.base/"fichas")

    def test_fluxo(self):
        self.sala.publicar("#digerir\nDe: 2026-05-01\nAté: 2026-06-30\nGesto")
        self.assertEqual(self.executar(), "em diálogo")
        self.sala.publicar("Discordo.")
        self.executar()
        self.sala.itens[2]["body"] = "Edição posterior"
        self.sala.publicar("#fichar")
        self.assertEqual(self.executar(), "aguardando")
        self.executar()
        self.percurso.assert_called_once()
        self.assertEqual(self.gerar.call_count, 3)
        ficha, = (self.base/"fichas").glob("*.md")
        for chave in ("Discordo.", "Gesto criador", "2026-05-30", "#issuecomment-3", "Consideração final"):
            self.assertIn(chave, ficha.read_text())
        self.assertNotIn("Edição posterior", ficha.read_text())

    def test_interrupcao(self):
        self.sala.publicar("#digerir\nGesto")
        publicar = self.sala.publicar

        def interromper(corpo):
            publicar(corpo)
            raise TimeoutError

        with patch.object(self.sala, "publicar", interromper), self.assertRaises(TimeoutError):
            self.executar()
        self.executar()
        self.gerar.assert_called_once()
        self.assertEqual(len(self.sala.itens), 2)

    def test_sem_pedido_valido(self):
        for texto in ("Olá", "#digerir\nDe: 2026-02-31\nGesto", "#digerir\nInexistente"):
            self.sala.publicar(texto)
            self.executar()
        self.gerar.assert_not_called()

    def test_sem_configuracao_nao_consulta_github(self):
        with patch.object(d, "_CONFIG", {}), patch.object(d, "api") as api:
            with self.assertRaisesRegex(RuntimeError, "Configure"):
                d.Sala().verificar()
            api.assert_not_called()

    def test_conta(self):
        with patch.object(d, "api", return_value=[[dict(user=dict(id=0))]]):
            self.assertEqual(d.Sala().ler(), [])
        with patch.object(d, "api", return_value=dict(id=0)), self.assertRaises(RuntimeError):
            d.Sala().verificar()
