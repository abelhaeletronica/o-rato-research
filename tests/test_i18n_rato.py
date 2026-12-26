"""Testes unitários da infraestrutura linguística (i18n_rato.py) e da Toca (P3b.1)."""

from __future__ import annotations

import json
import re
import os
import sqlite3
import string
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
import contratos_roer
import i18n_rato
import rato_toca
import roer


def _placeholders(texto: str) -> set[str]:
    return {
        field_name
        for _, field_name, _, _ in string.Formatter().parse(texto)
        if field_name is not None
    }


class I18nRatoTests(unittest.TestCase):
    def setUp(self) -> None:
        i18n_rato.limpar_idioma_sessao()
        self._env_antigo = os.environ.pop(i18n_rato.VAR_AMBIENTE_IDIOMA, None)

    def tearDown(self) -> None:
        i18n_rato.limpar_idioma_sessao()
        if self._env_antigo is not None:
            os.environ[i18n_rato.VAR_AMBIENTE_IDIOMA] = self._env_antigo
        else:
            os.environ.pop(i18n_rato.VAR_AMBIENTE_IDIOMA, None)

    def test_simetria_chaves_e_placeholders_pt_en(self) -> None:
        self.assertGreater(len(i18n_rato.MENSAGENS), 0)
        for chave, mapa in i18n_rato.MENSAGENS.items():
            with self.subTest(chave=chave):
                self.assertEqual(set(mapa.keys()), {"en", "pt"})
                self.assertTrue(mapa["en"].strip())
                self.assertTrue(mapa["pt"].strip())
                self.assertEqual(_placeholders(mapa["en"]), _placeholders(mapa["pt"]))

    def test_precedencia_e_idiomas_invalidos(self) -> None:
        # Padrão da edição pública é inglês
        self.assertEqual(i18n_rato.resolver_idioma(), "en")

        # Variável de ambiente inválida faz fallback seguro para o padrão ('en')
        os.environ[i18n_rato.VAR_AMBIENTE_IDIOMA] = "xx"
        self.assertEqual(i18n_rato.resolver_idioma(), "en")

        # Variável de ambiente válida
        os.environ[i18n_rato.VAR_AMBIENTE_IDIOMA] = "pt-BR"
        self.assertEqual(i18n_rato.resolver_idioma(), "pt")

        # CLI tem precedência sobre variável de ambiente
        self.assertEqual(i18n_rato.resolver_idioma("en"), "en")

        # CLI explícito inválido levanta ValueError
        with self.assertRaises(ValueError):
            i18n_rato.resolver_idioma("fr")

        with self.assertRaises(ValueError):
            i18n_rato.definir_idioma("de")

    def test_propagacao_para_subprocessos(self) -> None:
        i18n_rato.definir_idioma("pt")
        with (
            patch.object(rato_toca, "confirmar", return_value=True),
            patch.object(rato_toca, "pausar"),
            patch.object(rato_toca.subprocess, "run") as mock_run,
        ):
            mock_run.return_value = type("R", (), {"returncode": 0})()
            rato_toca.rodar(["python", "roer.py"])
            self.assertEqual(mock_run.call_args.kwargs["env"]["RATO_IDIOMA"], "pt")

        i18n_rato.definir_idioma("en")
        with (
            patch.object(rato_toca, "confirmar", return_value=True),
            patch.object(rato_toca, "pausar"),
            patch.object(rato_toca.subprocess, "run") as mock_run,
        ):
            mock_run.return_value = type("R", (), {"returncode": 0})()
            rato_toca.rodar(["python", "roer.py"])
            self.assertEqual(mock_run.call_args.kwargs["env"]["RATO_IDIOMA"], "en")

    def test_equivalencia_comandos_toca_pt_en(self) -> None:
        comandos_por_idioma: dict[str, list[str]] = {}
        envs_por_idioma: dict[str, str] = {}

        for lang in ("en", "pt"):
            i18n_rato.definir_idioma(lang)
            with (
                patch.object(rato_toca.console, "clear"),
                patch.object(rato_toca.console, "print"),
                patch.object(rato_toca, "escolher_numerado", return_value="ollama"),
                patch.object(rato_toca, "perguntar", side_effect=["qwen3.5:9b", "30"]),
                patch.object(rato_toca, "confirmar", side_effect=[False, True]),
                patch.object(rato_toca, "pausar"),
                patch.object(rato_toca.subprocess, "run") as mock_run,
            ):
                mock_run.return_value = type("R", (), {"returncode": 0})()
                with patch.object(rato_toca, "escolher", side_effect=["1", "1"]):
                    with patch("percurso.iniciar_atualizacoes") as atualizar:
                        rato_toca.menu_digerir()
                    atualizar.assert_called_once()
                comandos_por_idioma[lang] = mock_run.call_args.args[0]
                envs_por_idioma[lang] = mock_run.call_args.kwargs["env"]["RATO_IDIOMA"]

        self.assertEqual(comandos_por_idioma["en"], comandos_por_idioma["pt"])
        self.assertEqual(envs_por_idioma["en"], "en")
        self.assertEqual(envs_por_idioma["pt"], "pt")

    def test_menu_principal_preserva_nomes_lusofonos(self) -> None:
        for lang in ("en", "pt"):
            i18n_rato.definir_idioma(lang)
            tabela = rato_toca.renderizar_menu_principal()
            itens = rato_toca._itens_menu_principal()
            for i, nome in enumerate(("CAÇAR", "ARRUMAR", "ROER", "FAREJAR", "DIGERIR", "TOCA")):
                self.assertIn(nome, tabela.columns[1]._cells[i])
                self.assertIn(nome, itens[i]["etiqueta"])
                self.assertEqual(itens[i]["atalho"], str(i + 1))
            self.assertIs(rato_toca._menu_principal()["2"][2], rato_toca.menu_arrumar)
            self.assertIs(rato_toca._menu_principal()["7"][2], rato_toca.menu_idioma)

    def test_cli_help_e_propagacao_modulos_operacionais(self) -> None:
        scripts_dir = (Path(__file__).resolve().parents[1] / "rato" / "scripts")
        casos = (
            ("roer.py", "roer.cli.desc"),
            ("farejar.py", "farejar.cli.desc"),
            ("digerir.py", "digerir.cli.provedor"),
            ("limpar.py", "limpar.cli.desc"),
            ("converter.py", "converter.cli.desc"),
            ("catalogar.py", "catalogar.cli.desc"),
        )
        for script_nome, chave_esperada in casos:
            for lang in ("en", "pt"):
                with self.subTest(script=script_nome, idioma=lang):
                    env = dict(os.environ, PYTHONPATH=str(scripts_dir))
                    env.pop(i18n_rato.VAR_AMBIENTE_IDIOMA, None)
                    res = subprocess.run(
                        [sys.executable, str(scripts_dir / script_nome), "--idioma", lang, "--help"],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(res.returncode, 0, res.stderr)
                    # Verifica que a descrição/ajuda localizada está presente (ignorando quebras de linha)
                    texto_norm = " ".join(res.stdout.split())
                    trecho = " ".join(i18n_rato.t(chave_esperada, idioma=lang).split())[:32]
                    self.assertIn(trecho, texto_norm)

    def test_assinaturas_v2_v3_identicas_em_pt_e_en(self) -> None:
        sigs = {}
        caches = {}
        for lang in ("en", "pt"):
            i18n_rato.definir_idioma(lang)
            sigs[lang] = roer.assinatura_chamada(
                "ollama",
                "qwen3.5:9b",
                "leitura",
                num_predict=1800,
                temperature=0.2,
            )
            caches[lang] = list(roer.candidatos_cache("texto de exemplo", roer.PROMPT_LEITURA_BRUTA, sigs[lang]))
        self.assertEqual(sigs["en"], sigs["pt"])
        self.assertEqual(caches["en"], caches["pt"])

    def test_equivalencia_operacional_farejar_e_codigos_saida(self) -> None:
        scripts_dir = (Path(__file__).resolve().parents[1] / "rato" / "scripts")
        saidas_codigo = {}
        for lang in ("en", "pt"):
            with tempfile.TemporaryDirectory() as tmp:
                raiz = Path(tmp)
                pasta_md = raiz / "textos"
                pasta_md.mkdir()
                (pasta_md / "doc.md").write_text("---\ntitulo: Teste\n---\n\nConteudo de pesquisa documental.\n", encoding="utf-8")
                db = raiz / "bib.sqlite"
                env = dict(os.environ, PYTHONPATH=str(scripts_dir), RATO_IDIOMA=lang)
                r1 = subprocess.run(
                    [sys.executable, str(scripts_dir / "farejar.py"), "--db", str(db), "indexar", "--pasta", str(pasta_md)],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                r2 = subprocess.run(
                    [sys.executable, str(scripts_dir / "farejar.py"), "--db", str(db), "buscar", "pesquisa", "--busca", "palavras"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                saidas_codigo[lang] = (r1.returncode, r2.returncode)
                conn = sqlite3.connect(db)
                qtd = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                conn.close()
                self.assertEqual(qtd, 1)
        self.assertEqual(saidas_codigo["en"], (0, 0))
        self.assertEqual(saidas_codigo["pt"], (0, 0))

    def test_equivalencia_documentos_e_registros_roer_pt_en(self) -> None:
        class RelogioFixo(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 2, 3, 4, 5, tzinfo=tz)

        leitura_json = json.dumps(
            {
                "natureza_do_trecho": "textual",
                "movimento": "Apresenta a separação de camadas documentais.",
                "conceitos_estruturantes": ["proveniência"],
                "zonas_densas": ["A mediação computacional deixa inscrições observáveis."],
                "referencias": ["Autor Exemplo"],
                "palavras_chave": ["proveniencia", "infraestrutura"],
            },
            ensure_ascii=False,
        )
        item = {"texto": "Observação metodológica verificável.", "partes_referidas": [1]}
        ficha_json = json.dumps(
            {campo: [item] for campo in contratos_roer.CAMPOS_FICHA}
            | {"palavras_chave_finais": ["proveniencia", "infraestrutura"]},
            ensure_ascii=False,
        )

        def fake_gerar(_provedor, _modelo, prompt, *_args, **kwargs):
            etapa = kwargs.get("etapa", "")
            raw = leitura_json if ("leitura" in etapa or "natureza_do_trecho" in prompt) else ficha_json
            return raw, {"done": True, "done_reason": "stop"}

        artefatos: dict[str, dict[str, str]] = {}
        for lang in ("en", "pt"):
            i18n_rato.definir_idioma(lang)
            with tempfile.TemporaryDirectory() as tmp:
                raiz = Path(tmp)
                md = raiz / "doc.md"
                md.write_text("---\ntitulo: Teste I18n\nautor: Autor Exemplo\nano: 2026\n---\n\nTexto de teste.\n", encoding="utf-8")
                saida = raiz / "fichas"
                leituras = raiz / "leituras"
                sqlite_db = raiz / "bib.sqlite"
                cache_dir = raiz / "cache"
                with (
                    patch.object(roer, "CACHE_DIR", cache_dir),
                    patch.object(roer, "datetime", RelogioFixo),
                    patch.object(roer, "verificar_markdown", return_value=False),
                    patch("fluxo_estruturado_roer.gerar", side_effect=fake_gerar),
                ):
                    res = roer.processar_documento(
                        md,
                        saida,
                        leituras,
                        modelo="qwen3.5:9b",
                        sqlite_busca_path=sqlite_db,
                        indexar_sqlite=False,
                        modo="completo",
                        formato_saida="json",
                    )
                self.assertEqual(res.get("status"), "ok")
                artefatos[lang] = {}
                carimbos_integridade = 0
                for pasta in (saida, leituras):
                    for arq in sorted(pasta.rglob("*")):
                        if arq.is_file():
                            rel = arq.relative_to(raiz).as_posix()
                            conteudo = arq.read_text(encoding="utf-8").replace(str(raiz), "<TMP>")
                            if rel.endswith(".md"):
                                conteudo = re.sub(r"(?m)^geracao-meta-sha256: [0-9a-f]{64}$",
                                                  "geracao-meta-sha256: <HASH-LOCAL>", conteudo)
                                # Cada geração independente cria um objeto novo, com doc_uid próprio.
                                conteudo, n_uid = re.subn(r"(?m)^doc_uid: [0-9a-f-]{36}$",
                                                          "doc_uid: <UID-PROPRIO>", conteudo)
                                self.assertEqual(n_uid, 1, rel)
                            if rel.endswith(".json"):
                                obj = json.loads(conteudo)
                                if "registrado_em" in obj:
                                    self.assertEqual(obj["registrado_em"], "2026-01-02T03:04:05")
                                    carimbos_integridade += 1
                                obj.pop("data_geracao", None)
                                obj.pop("gerado_em", None)
                                obj.pop("timestamp", None)
                                obj.pop("registro_id", None)
                                conteudo = json.dumps(obj, sort_keys=True, ensure_ascii=False)
                            artefatos[lang][rel] = conteudo
                self.assertGreater(carimbos_integridade, 0)

        self.assertGreater(len(artefatos["en"]), 0)
        self.assertEqual(set(artefatos["en"].keys()), set(artefatos["pt"].keys()))
        for rel in artefatos["en"]:
            if rel.endswith(".md"):
                # Ignora apenas o carimbo de data diária se presente, garantindo conteúdo equivalente
                self.assertEqual(artefatos["en"][rel], artefatos["pt"][rel])
            else:
                self.assertEqual(artefatos["en"][rel], artefatos["pt"][rel])


if __name__ == "__main__":
    unittest.main()
