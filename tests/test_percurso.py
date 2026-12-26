import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, Mock
from uuid import uuid4

import percurso as p
from identidade_documental.registro import novo_documento
from leitor_farejar import Leitor
import rato_toca
import toca_percurso


class TestPercurso(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(p, "ISSUE", "https://github.com/example/research/issues/1"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        self.mem = self.raiz / ".rato/percurso"
        self.c = dict(id=19, user={"login": "equipe"}, body="Voz relatada",
                      created_at="2026-05-01T22:00:00Z", updated_at="2026-05-01T22:00:00Z",
                      html_url=p.ISSUE + "#issuecomment-19")
        self.e = p.Evento("uid", "2026-03-01", "Nota", "Matéria", "", "Data", "Autor", "Corpo")

    def test_datas_sobrevivem_a_reconstrucao(self):
        doc = novo_documento(str(uuid4()), "markdown_fonte")
        caminho = "textos-limpos/a.md"
        doc["localizacao"].update(estado="presente", caminho=caminho)
        doc["ocorrencias"].append(dict(caminho=caminho, desde="2026-01-03"))
        doc["aprovacoes"].append(dict(em="2026-01-04"))
        reg = p.Registro()
        reg.adicionar(doc)
        path = self.raiz / "proveniencia/identidades/registro.jsonl"
        path.parent.mkdir(parents=True)
        reg.gravar(path)
        db = self.raiz / p.SQLITE_BUSCA_PADRAO
        db.parent.mkdir(exist_ok=True, parents=True)
        conn = sqlite3.connect(db)
        conn.executescript("""
        CREATE TABLE obras(id, criado_em, rato_id);
        CREATE TABLE documentos(caminho, titulo, obra_id, atualizado_em);
        INSERT INTO obras VALUES(1, '2026-01-01', 'r');
        INSERT INTO documentos VALUES('textos-limpos/a.md','Obra',1,'2026-03-01');
        """)
        conn.close()
        self.assertEqual(p.preservar_datas(self.raiz, self.mem), 1)
        db.unlink()
        self.assertEqual({e.tipo: e.dia for e in p.biblioteca(self.raiz, self.mem)},
                         {"Registro": "2026-01-03", "Obra": "2026-01-01", "Aprovação": "2026-01-04"})

    def test_vinculo_farejar_com_acento_decomposto(self):
        pasta = self.raiz / "fichas/farejadas"
        pasta.mkdir(parents=True)
        (pasta / "farejada-pote\u0302ncia.md").write_text("Teste")
        busca = dict(id="20261201-080000-0123456789ab", consulta="gesto",
                     fichas=[dict(arquivo="farejada-potência.md")])
        with patch("investigacoes.Arquivo.historico", return_value=[busca]):
            evento, ficha = p.fichas(self.raiz)
        self.assertIn(evento.id, ficha.vinculos)
        self.assertEqual(p.relacionados([evento, ficha], evento), [ficha])

    def test_sala_uma_tentativa_por_dia_mesmo_offline(self):
        p.importar_sala([self.c], self.mem)
        with patch.object(p, "sincronizar_sala", side_effect=[OSError("offline"), 0]) as sync:
            for data in ("2026-05-01", "2026-05-01", "2026-05-02", "2026-05-02"):
                p.atualizar_diaria("sala", p.sincronizar_sala, self.mem, hoje=data)
            self.assertEqual(sync.call_count, 2)
        self.assertEqual(next(p.sala(self.mem)).ler(), self.c["body"])

    def test_sala_ignora_outra_toca_em_execucao(self):
        with p.bloquear_arquivo(self.mem / "sala.lock"), patch.object(p, "sincronizar_sala") as sync:
            p.atualizar_diaria("sala", p.sincronizar_sala, self.mem)
            sync.assert_not_called()

    def test_pesquisa_avanca_sem_sobrescrever_edicoes(self):
        import subprocess
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Teste", "-c", "user.email=t@example.org",
                            "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)
        origem = self.raiz / "origem"
        repo = self.raiz / "pesquisa"
        git("init", "-b", "main", str(origem))
        nota = origem / "nota.md"
        nota.write_text("primeira")
        git("-C", str(origem), "add", "nota.md")
        git("-C", str(origem), "commit", "-m", "início")
        git("clone", str(origem), str(repo))
        nota.write_text("segunda")
        git("-C", str(origem), "commit", "-am", "atualizar")
        self.assertEqual(p.sincronizar_pesquisa(repo), "concluída")
        self.assertEqual((repo / "nota.md").read_text(), "segunda")
        (repo / "nota.md").write_text("rascunho")
        nota.write_text("terceira")
        git("-C", str(origem), "commit", "-am", "outra")
        self.assertEqual(p.sincronizar_pesquisa(repo), "edições locais")
        self.assertEqual((repo / "nota.md").read_text(), "rascunho")

    def test_saida_digerir_preserva_identidade_sem_duplicar(self):
        import digerir
        from config_rato import fonte_para_indexacao
        pasta = self.raiz / p.SAIDA_DIGERIR
        ficha = p.registrar("Hipótese temporal", "Gesto e matéria", "Texto", [self.e],
                            self.mem, autor="Terra", saida=pasta)
        self.assertIn("gesto-e-materia", ficha.name)
        self.assertFalse(fonte_para_indexacao(ficha.relative_to(self.raiz)))
        uid = ficha.stem.split("_")[-1]
        antiga = self.mem / "registros" / (uid + ".md")
        antiga.parent.mkdir(parents=True)
        antiga.write_bytes(ficha.read_bytes())
        e, = p.registros(self.mem, pasta)
        self.assertEqual((e.id, e.referencia, e.vinculos), (uid, str(ficha), ("uid",)))
        with patch.object(digerir, "DIGESTOES_DIR", pasta):
            digerir.salvar_digestao("Outra", "openai", "Terra")
        self.assertEqual({e.tipo for e in p.registros(self.mem, pasta)}, {"Digestão", "Hipótese temporal"})

    def test_sala_versoes_e_conta(self):
        self.assertEqual(p.importar_sala([self.c, self.c], self.mem), 1)
        nova = dict(self.c, updated_at="2026-05-03T22:00:00Z", body="Editado")
        self.assertEqual(p.importar_sala([nova], self.mem), 1)
        self.assertEqual(p.importar_sala([self.c], self.mem), 0)
        e, = p.sala(self.mem)
        self.assertEqual((e.dia, e.ler()), ("2026-05-01", "Editado"))
        self.assertIn("Conta equipe", e.autoria)
        self.assertEqual(len(json.loads((self.mem / "sala.json").read_text())["19"]), 2)
        with self.assertRaises(ValueError):
            p.importar_sala([dict(self.c, html_url="outra")], self.mem)

    def test_notas_filtro_e_vinculos(self):
        repo = self.raiz / "pesquisa"
        (repo / "notas").mkdir(parents=True)
        (repo / "notas/a.md").write_text("# Matéria\nData: 10/04/2026\n\nArgumento")
        e, = p.notas(repo)
        self.assertEqual(p.filtrar([e], "materia", "2026-04-10", "2026-04-10"), [e])
        self.assertFalse(p.filtrar([e], fim="2026-04-09"))
        p.registrar("Reflexão", "Gesto", "Resposta", [e], self.mem)
        r, = p.registros(self.mem)
        self.assertEqual(p.relacionados([r, e], e), [r])
        self.assertIn("Resposta", r.ler())
        self.assertIn("Argumento", p.pedido([e], "Pergunta"))
        self.assertNotIn("Resposta", p.pedido([e], "Pergunta"))

    def test_correspondencia_local(self):
        path = p.correspondencia([self.e], self.mem)
        self.assertIn("Message-ID:", path.read_text())
        self.assertNotIn("\nTo:", path.read_text())

    def test_referencia_externa_antiga_permanece_legivel(self):
        p.registrar("Web", "Gesto", "https://doi.org/10/x", memoria=self.mem, autor="Crossref")
        evento, = p.registros(self.mem)
        self.assertIn("doi.org/10/x", evento.ler())

    def test_entrada_toca_sem_inferencia(self):
        with patch.object(rato_toca, "cabecalho"), patch.object(rato_toca, "escolher", side_effect=["2","0"]), \
             patch.object(p, "percurso", return_value=[self.e]) as listar, patch.object(rato_toca, "rodar") as rodar:
            with patch("percurso.iniciar_atualizacoes") as atualizar:
                rato_toca.menu_digerir()
            atualizar.assert_called_once()
            listar.assert_called_once()
            rodar.assert_not_called()

    def test_filtro_abre_meses_sem_precisar_escolher_um(self):
        ui = Mock()
        ui.escolher.side_effect = ["2", "0"]
        ui.perguntar.side_effect = ["2026-03-01", "2026-03-31", "materia"]
        ui.selecionar_com_setas.return_value = None
        with patch.object(p, "percurso", return_value=[self.e]):
            toca_percurso.navegar(ui)
        ui.selecionar_com_setas.assert_called_once()
        self.assertIn("Março de 2026", ui.selecionar_com_setas.call_args.args[1][0])

    def test_filtro_sem_resultados_avisa_imediatamente(self):
        ui = Mock()
        ui.escolher.side_effect = ["2", "0"]
        ui.perguntar.side_effect = ["", "", "ausente"]
        with patch.object(p, "percurso", return_value=[self.e]):
            toca_percurso.navegar(ui)
        ui.selecionar_com_setas.assert_not_called()
        ui.console.print.assert_called_once_with("Sem registros nesse recorte.", markup=False, highlight=False)

    def test_meses_preservam_cursor_e_marcacoes(self):
        from dataclasses import replace
        ui = Mock()
        eventos = [replace(self.e, id=str(i), dia=d) for i, d in enumerate(
            ("2026-03-20", "2026-03-01", "2025-03-02", ""))]
        ui.selecionar_com_setas.side_effect = [0, 1, None, 1, 0, None, None]
        ui.escolher.return_value = "m"
        marcados = {}
        toca_percurso.percorrer(ui, eventos, eventos, marcados)
        chamadas = ui.selecionar_com_setas.call_args_list
        meses = chamadas[0].args[1]
        self.assertIn("Março de 2026", meses[0])
        self.assertIn("2 registros", meses[0])
        self.assertIn("Março de 2025", meses[1])
        self.assertIn("Sem data", meses[2])
        self.assertEqual(chamadas[2].kwargs["inicial"], 1)
        self.assertIn("✓", chamadas[2].args[1][1])
        self.assertEqual(chamadas[-1].kwargs["inicial"], 1)
        self.assertIn("✓ 1", chamadas[-1].args[1][0])
        self.assertEqual(set(marcados), {"1", "2"})

    def test_menu_sem_registro_avulso(self):
        ui = Mock()
        ui.escolher.side_effect = ["0"]
        with patch.object(p, "percurso", return_value=[]), patch.object(p, "sincronizar_sala") as sala:
            toca_percurso.navegar(ui)
        opcoes = ui.escolher.call_args.args[1]
        self.assertNotIn("Registrar experiência", opcoes.values())
        sala.assert_not_called()
        self.assertEqual(set(opcoes), {"1", "2", "t", "0"})

    def test_recusa_envio(self):
        ui = Mock()
        ui.perguntar.side_effect = ["questão", "terra"]
        ui.escolher.return_value = "2"
        ui.confirmar.return_value = False
        with patch("digerir.chamar_modelo") as gerar:
            toca_percurso.refletir(ui, [self.e])
            gerar.assert_not_called()

    async def test_farejar_preenchido_sem_executar(self):
        arquivo = Mock()
        arquivo.historico.return_value = []
        app = Leitor(arquivo, pergunta_inicial="O que é o gesto?")
        async with app.run_test(size=(110, 40)) as pilot:
            await pilot.pause()
            self.assertEqual(app.screen.query_one("#pergunta").value, "O que é o gesto?")
            arquivo.buscar.assert_not_called()


class TestDigestaoTemporal(unittest.TestCase):
    def evento(self, chave, data, texto, tipo="Pesquisa"):
        return p.Evento(chave, data, tipo, "Nota", "origem.md", "Data declarada", "Autor", texto)

    def test_trecho_literal_longe_do_inicio_sem_frontmatter(self):
        import digestao_temporal as dt
        texto = "---\ntitulo: reservado\n---\n" + "gesto " * 1200 + "\n\nA potência da argila."
        e = self.evento("a", "2026-03-01", texto)
        ev, = dt.recuperar([e], "potencia")
        self.assertGreater(ev.inicio, 4500)
        self.assertEqual(texto[ev.inicio:ev.fim], ev.trecho)
        self.assertIn("potência", ev.trecho)
        self.assertFalse(dt.recuperar([e], "reservado"))

    def test_periodo_inclusivo_sem_originais_tecnicos_ou_hipotese_recursiva(self):
        import digestao_temporal as dt
        eventos = [self.evento(k, d, "barro") for k, d in enumerate(
            ("2026-03-31", "2026-04-01", "2026-04-30", "2026-05-01", ""))]
        eventos.extend(self.evento(t, "2026-04-20", "barro", t)
                       for t in ("Registro", "Obra", "Aprovação", "Hipótese temporal"))
        a = dt.recuperar(eventos, "barro", "2026-04-01", "2026-04-30")
        self.assertEqual([x.evento.id for x in a], [1, 2])
        with self.assertRaises(ValueError):
            dt.recuperar(eventos, "barro", "2026-02-31")
        with self.assertRaises(ValueError):
            dt.recuperar(eventos, "como ?")

    def test_limites_temporais_e_um_trecho_por_evento(self):
        import digestao_temporal as dt
        eventos = [self.evento(i, "2026-01-01", "argila " * 500) for i in range(10)]
        eventos.append(self.evento(10, "2026-02-01", "argila"))
        a = dt.recuperar(eventos, "argila")
        self.assertEqual(len({x.evento.id for x in a}), 6)
        self.assertEqual(len(a), 6)
        self.assertEqual(a[-1].evento.id, 10)
        muitos = [self.evento(i, f"{2020+i//12}-{1+i%12:02}-01", "argila") for i in range(30)]
        a = dt.recuperar(muitos, "argila")
        self.assertEqual(len(a), 20)
        self.assertEqual((a[0].evento.id, a[-1].evento.id), (0, 29))

    def test_terra_exige_referencias_validas(self):
        import digestao_temporal as dt
        evs = dt.recuperar([self.evento("a", "2026-04-01", "matéria")], "materia")
        for texto in ("Nada", "Talvez [E1] [E2]"):
            with self.assertRaises(ValueError):
                dt.montar(texto, evs, "abril")

    def test_interface_terra_com_previa_e_gravacao_privada(self):
        from unittest.mock import MagicMock
        import digerir
        ui = MagicMock()
        ui.perguntar.side_effect = ["Gesto", "", ""]
        ui.confirmar.side_effect = [False, True, True]
        e = self.evento("a", "2026-04-01", "Gesto no barro")
        with patch.object(p, "percurso", return_value=[e]), patch.object(p, "registrar") as salvar, \
                patch.object(digerir, "carregar_env_local"), \
                patch.object(digerir, "chamar_modelo", return_value="Hipótese [E1]") as gerar:
            toca_percurso.digerir_questao(ui)
        gerar.assert_called_once()
        self.assertEqual(gerar.call_args.args[1:], ("openai", digerir.MODELO_TERRA))
        self.assertIn("Gesto no barro", gerar.call_args.args[0])
        self.assertIn("Gesto no barro", str(ui.console.print.call_args_list[2].args[0]))
        self.assertNotIn("Registros selecionados em JSON", str(ui.console.print.call_args_list))
        self.assertEqual(salvar.call_args.args[3], [e])
        self.assertIn("> Gesto no barro", salvar.call_args.args[2])

    def test_sem_envio_ao_cancelar_ou_sem_evidencias(self):
        from unittest.mock import MagicMock
        for termo in ("gesto", "cerâmica"):
            ui = MagicMock()
            ui.perguntar.side_effect = [termo, "", ""]
            ui.confirmar.return_value = False
            with patch.object(p, "percurso", return_value=[self.evento("a", "2026-04-01", "gesto")]), \
                    patch("digerir.chamar_modelo") as gerar, patch.object(p, "registrar") as salvar:
                toca_percurso.digerir_questao(ui)
                gerar.assert_not_called()
                salvar.assert_not_called()

    def test_integrais_e_contexto_do_roer(self):
        import digestao_temporal as dt
        texto = "prólogo " * 390 + "\n\n# Potência\n\n" + "gesto " * 389 + "fim"
        for tipo in ("Pesquisa", "Reflexão", "Sala IA"):
            e = self.evento(tipo, "2026-04-04", texto, tipo)
            ev, = dt.recuperar([e], "potência")
            self.assertEqual(ev.trecho, texto)
        corpo = "# Outra parte\n\nIntrodução\n\n### Gesto\n\n" + "antes " * 120 + "\n\nPotência.\n\n" + "depois " * 120
        e = self.evento("x", "2026-04-04", corpo, "Roer")
        ev, = dt.recuperar([e], "potência")
        self.assertIn("antes", ev.trecho)
        self.assertIn("depois", ev.trecho)
        self.assertNotIn("Introdução", ev.trecho)
        self.assertEqual(corpo[ev.inicio:ev.fim], ev.trecho)

    def test_prefere_secao_interpretativa(self):
        import digestao_temporal as dt
        texto = "# Ficha\n## Consulta\nGesto gesto gesto\n#### Hipótese\nUma leitura do gesto.\n## Outra\nFim."
        for tipo in ("Digestão", "Costura", "Farejar"):
            e = self.evento(tipo, "2026-04-04", texto, tipo)
            ev, = dt.recuperar([e], "gesto")
            self.assertEqual(ev.trecho, "#### Hipótese\nUma leitura do gesto.\n")
            self.assertEqual(texto[ev.inicio:ev.fim], ev.trecho)

    def test_buscas_agrupadas_por_mes_e_com_vinculos(self):
        import digestao_temporal as dt
        from dataclasses import replace
        eventos = [replace(self.evento(str(n), data, f"Potência\nPosição {n}", "Busca"), consulta=q)
                   for n, (data, q) in enumerate([("2026-05-03", "Potência."),
                                                ("2026-05-01", "potência"), ("2026-06-02", "Potência")])]
        a = dt.recuperar(eventos, "potencia")
        self.assertEqual(len(a), 2)
        self.assertEqual(dt.registros_selecionados(a), [eventos[1], eventos[0], eventos[2]])
        self.assertIn("Posição 0", dt.preparar(a, "potência", "2026"))
        self.assertIn("Consulta repetida · 2026-05-03", dt.montar("[E1]", a, "2026"))

    def test_diversidade_mensal(self):
        import digestao_temporal as dt
        candidatos = [dt.Evidencia(self.evento(i, "2026-01-10", "x", tipo), 0, 1, "x")
                      for i, tipo in enumerate(["Farejar"] * 6 + ["Pesquisa", "Costura"])]
        selecao = dt.distribuir(candidatos)
        self.assertEqual([ev.evento.id for ev in selecao], [0, 6, 7, 1, 2])


class TestPreviaTemporal(unittest.IsolatedAsyncioTestCase):
    async def test_leitura_pedido_confirmacao_e_cancelamento(self):
        from digestao_temporal import Evidencia
        from textual.widgets import OptionList
        evs = []
        for i, data in enumerate(["2026-03-05", "2026-05-01"]):
            e = p.Evento(str(i), data, "Pesquisa", "Argila", "nota.md", "Data", "Autor", f"Corpo {i}")
            evs.append(Evidencia(e, 0, len(e.texto), e.texto))
        linhas = list(toca_percurso.linhas_previa(evs))
        self.assertEqual([x[0] for x in linhas], ["Março de 2026", "Maio de 2026"])
        for tecla in ("escape", "g"):
            app = toca_percurso.tela_previa("Prévia", linhas, "Pedido técnico")
            async with app.run_test(size=(110, 30)) as pilot:
                await pilot.pause()
                indice = app.query_one(OptionList)
                self.assertEqual(indice.highlighted, 1)
                await pilot.press("down")
                self.assertEqual(indice.highlighted, 3)
                await pilot.press("p")
                self.assertFalse(indice.display)
                await pilot.press("p")
                self.assertTrue(indice.display)
                await pilot.press(tecla)
            self.assertEqual(app.resultado, tecla == "g")
