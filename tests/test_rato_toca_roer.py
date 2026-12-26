import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
import rato_toca


class TocaRoerTests(unittest.TestCase):
    def test_diagnosticos_novos_e_legados_sao_encontrados(self):
        import hashlib
        import json
        import tempfile
        from registros_roer import RegistrosRoer

        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            fonte = raiz / "textos-limpos" / "obra.md"
            fonte.parent.mkdir()
            fonte.write_text("---\ntitle: Obra\n---\n\n# Corpo\n\nTexto.", encoding="utf-8")
            leituras = raiz / "fichas" / "leituras-brutas"
            registros = RegistrosRoer(leituras.parent / "geracoes-canonicas", fonte)
            legada = registros.raiz_fonte / hashlib.sha256(fonte.read_bytes()).hexdigest()
            for destino in (registros.pasta, legada):
                diagnosticos = destino / "diagnosticos"
                diagnosticos.mkdir(parents=True)
                (diagnosticos / "falha.json").write_text(json.dumps({
                    "identidade": {"etapa": "condensacao_r3_g1", "inferência": {
                        "provedor": "openai", "requisicao": {"max_output_tokens": 6000}}},
                    "erro": "incomplete: max_output_tokens",
                }))
            encontrados = rato_toca.diagnosticos_roer(str(fonte.parent), str(leituras), fonte.name)
            self.assertEqual(len(encontrados), 2)
            self.assertEqual(rato_toca.falha_recente_limite_roer(
                str(fonte.parent), str(leituras), fonte.name, set()), ("condensacao_r3_g1", 6000))

    def gerar_comando(self, modo, escolhas, modelos=None, codigo=0):
        import os
        with patch.dict(os.environ, {"RATO_IDIOMA": "pt"}), \
             patch.object(rato_toca, "escolher_por_inicial", return_value=modo), \
             patch.object(rato_toca, "escolher_numerado", side_effect=escolhas), \
             patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": (modelos or {}).get(nome, padrao)), \
             patch.object(rato_toca, "selecionar_arquivo_markdown", return_value="exemplo.md"), \
             patch.object(rato_toca, "adicionar_flag"), \
             patch.object(rato_toca, "confirmar", return_value=False), \
             patch.object(rato_toca, "rodar", return_value=codigo) as rodar:
            rato_toca.menu_roer()
            return rodar.call_args.args[0]

    def test_comparacao_legado_exige_aceite_e_preserva_destinos(self):
        from tempfile import TemporaryDirectory
        import roer
        with TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            antigo = raiz / "fichas/leituras-brutas/LEITURA_exemplo.md"
            antigo.parent.mkdir(parents=True)
            antigo.write_text("Leitura anterior")
            for aceite in (False, True):
                with (patch.object(rato_toca, "PROJECT_ROOT", raiz),
                      patch.object(rato_toca, "escolher_por_inicial", return_value="completo"),
                      patch.object(rato_toca, "escolher_numerado", return_value="ollama"),
                      patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": padrao),
                      patch.object(rato_toca, "selecionar_arquivo_markdown", return_value="exemplo.md"),
                      patch.object(rato_toca, "confirmar", return_value=aceite),
                      patch.object(rato_toca, "adicionar_flag"),
                      patch.object(rato_toca, "rodar", return_value=0) as rodar):
                    rato_toca.menu_roer()
                    if not aceite:
                        rodar.assert_not_called()
                        continue
                    args = rodar.call_args.args[0]
                    self.assertIn("--comparar", args)
                    self.assertIn("--sintese-imanente", args)
                    self.assertIn("--relacional", args)
                    self.assertNotIn("--forcar", args)
                    roer.validar_destinos_comparacao(Path(args[args.index("--leituras")+1]),
                                                     Path(args[args.index("--saida")+1]))

    def test_atalhos_roer(self):
        with (patch.object(rato_toca, "cabecalho"),
              patch.object(rato_toca.ui, "ativa", return_value=True),
              patch.object(rato_toca.ui, "escolher", return_value="voltar") as menu):
            rato_toca.menu_roer()
        itens = menu.call_args.args[1]
        self.assertEqual({i["atalho"]: i["valor"] for i in itens},
                         dict(c="completo", i="imanente", r="relacional", t="retomar", v="voltar"))
        self.assertEqual(menu.call_args.args[3], "voltar")

    def test_modos_de_leitura(self):
        self.assertIn("--relacional", self.gerar_comando("completo", ["ollama"]))
        self.assertNotIn("--relacional", self.gerar_comando("imanente", ["ollama"]))
        self.assertIn("--somente-relacional", self.gerar_comando("relacional", []))
        self.assertNotIn("--sintese-imanente", self.gerar_comando("relacional", []))
        self.assertIn("--sintese-imanente", self.gerar_comando("imanente", ["ollama"]))
        args = self.gerar_comando("retomar", ["ollama", "leitura"])
        self.assertEqual(args[args.index("--modo") + 1], "fichar")
        self.assertNotIn("--retomar-apenas-ficha-final", args)

    def test_terra_aplica_perfil_sem_perguntas_adicionais(self):
        args = self.gerar_comando("completo", ["openai"])
        i = args.index("--orcamento-leitura-openai")
        self.assertEqual(args[i+1], "1800")
        i = args.index("--orcamento-condensacao-openai")
        self.assertEqual(args[i+1:i+6], ["2500", "4000", "6000", "--orcamento-ficha-openai", "16000"])
        self.assertIn("--reutilizar-orcamentos-openai", args)

    def test_ollama_e_outro_modelo_openai_conservam_orcamentos(self):
        for args in (
            self.gerar_comando("completo", ["ollama"]),
            self.gerar_comando("completo", ["openai"], {
                "Modelo OpenAI para leitura": "outro", "Modelo OpenAI para ficha": "outro",
            }),
        ):
            self.assertFalse(any(arg.startswith("--orcamento-") for arg in args))

    def test_hibrido_aplica_apenas_o_orcamento_da_etapa_terra(self):
        args = self.gerar_comando("completo", ["hibrido", "ollama", "openai"])
        self.assertNotIn("--orcamento-leitura-openai", args)
        self.assertIn("--orcamento-ficha-openai", args)
        self.assertNotIn("--embeddings", args)
        for opcao in ("--embeddings", "--modelo-embedding", "--provedor-embedding", "--sqlite"):
            self.assertNotIn(opcao, args)

    def test_retomadas_com_cache_obrigatorio(self):
        args = self.gerar_comando("retomar", ["openai", "ficha"])
        self.assertIn("--retomar-apenas-ficha-final", args)
        args = self.gerar_comando("retomar", ["openai", "3"])
        i = args.index("--retomar-condensacao-openai-na-rodada")
        self.assertEqual(args[i+1], "3")

    def test_comunica_codigos_operacionais(self):
        for codigo, trecho in ((1, "incompleto"), (2, "pré-requisitos")):
            with self.subTest(codigo=codigo), patch.object(rato_toca.console, "print") as imprimir:
                self.gerar_comando("completo", ["ollama"], codigo=codigo)
                self.assertTrue(any(trecho in str(c.args) for c in imprimir.call_args_list))

    def test_confirma_retentativa_paga_apenas_apos_diagnostico_novo(self):
        with patch.object(rato_toca, "escolher_por_inicial", return_value="completo"), \
             patch.object(rato_toca, "escolher_numerado", return_value="openai"), \
             patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": padrao), \
             patch.object(rato_toca, "selecionar_arquivo_markdown", return_value="exemplo.md"), \
             patch.object(rato_toca, "adicionar_flag"), \
             patch.object(rato_toca, "diagnosticos_roer", return_value=set()), \
             patch.object(rato_toca, "falha_recente_limite_roer", return_value=("condensacao_r3_g1", 6000)), \
             patch.object(rato_toca, "confirmar", return_value=True) as confirmar, \
             patch.object(rato_toca, "rodar", side_effect=[1, 0]) as rodar:
            rato_toca.menu_roer()
        self.assertEqual(rodar.call_count, 2)
        tentativa = rodar.call_args.args[0]
        self.assertEqual(tentativa[tentativa.index("--retomar-etapa-openai") + 1], "condensacao_r3_g1")
        self.assertEqual(tentativa[tentativa.index("--orcamento-retomada-openai") + 1], "16000")
        self.assertTrue(confirmar.called)

    def test_recusa_nao_faz_nova_chamada(self):
        with patch.object(rato_toca, "escolher_por_inicial", return_value="completo"), \
             patch.object(rato_toca, "escolher_numerado", return_value="openai"), \
             patch.object(rato_toca, "perguntar", side_effect=lambda nome, padrao="": padrao), \
             patch.object(rato_toca, "selecionar_arquivo_markdown", return_value="exemplo.md"), \
             patch.object(rato_toca, "adicionar_flag"), \
             patch.object(rato_toca, "diagnosticos_roer", return_value=set()), \
             patch.object(rato_toca, "falha_recente_limite_roer", return_value=("condensacao_r3_g1", 6000)), \
             patch.object(rato_toca, "confirmar", return_value=False), \
             patch.object(rato_toca, "rodar", return_value=1) as rodar:
            rato_toca.menu_roer()
        self.assertEqual(rodar.call_count, 1)

    def test_diagnostico_antigo_nao_dispara_retentativa(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "falha.json"
            caminho.write_text(json.dumps({
                "erro": "OpenAI encerrou com incomplete: max_output_tokens",
                "identidade": {"etapa": "sintese_r3_g1", "inferência": {
                    "provedor": "openai", "requisicao": {"max_output_tokens": 6000},
                }},
            }), encoding="utf-8")
            with patch.object(rato_toca, "diagnosticos_roer", return_value={caminho}):
                self.assertIsNone(rato_toca.falha_recente_limite_roer("x", "y", "z", set()))
                self.assertIsNone(rato_toca.falha_recente_limite_roer("x", "y", "z", {caminho}))

    def test_rato_sh_respeita_precedencia_de_interpretadores(self):
        import importlib
        import os
        import shutil
        import subprocess
        import tempfile

        wrapper_origem = (Path(__file__).resolve().parents[1] / "rato" / "scripts") / "rato.sh"
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            scripts = raiz / "rato" / "scripts"
            scripts.mkdir(parents=True)
            wrapper = scripts / "rato.sh"
            shutil.copy2(wrapper_origem, wrapper)
            (scripts / "converter.py").write_text(
                "import os, sys; print(os.path.realpath(sys.executable))\n",
                encoding="utf-8",
            )

            def criar_python_stub(caminho: Path, etiqueta: str) -> None:
                caminho.parent.mkdir(parents=True, exist_ok=True)
                caminho.write_text(
                    "#!/usr/bin/env bash\n"
                    "if [[ \"${1:-}\" == \"-c\" ]]; then exit 0; fi\n"
                    f"echo '{etiqueta}'\n",
                    encoding="utf-8",
                )
                caminho.chmod(0o755)

            py_incompativel = raiz / "bad_py" / "bin" / "python"
            py_incompativel.parent.mkdir(parents=True, exist_ok=True)
            py_incompativel.write_text(
                "#!/usr/bin/env bash\n"
                "if [[ \"${1:-}\" == \"-c\" ]]; then echo '/fake/python'; echo 'pypdf,PIL'; exit 1; fi\n"
                "echo 'should-not-run'\n",
                encoding="utf-8",
            )
            py_incompativel.chmod(0o755)

            py_env = raiz / "env_py" / "bin" / "python"
            py_venv = raiz / "active_venv" / "bin" / "python"
            py_local = raiz / ".venv" / "bin" / "python"
            py_dedicado = raiz / "home" / ".venvs" / "o-rato" / "bin" / "python"
            criar_python_stub(py_env, "from-rato-python")
            criar_python_stub(py_venv, "from-virtual-env")
            criar_python_stub(py_local, "from-dot-venv")
            criar_python_stub(py_dedicado, "from-dedicated-env")

            base_env = {k: v for k, v in os.environ.items() if k not in ("RATO_PYTHON", "VIRTUAL_ENV")}
            base_env["HOME"] = str(raiz / "home")

            res_local = subprocess.run(
                ["bash", str(wrapper), "converter", "--help"],
                env=base_env, text=True, capture_output=True, check=True,
            )
            self.assertEqual(res_local.stdout.strip(), "from-dedicated-env")

            py_dedicado.unlink()
            res_ausente = subprocess.run(
                ["bash", str(wrapper), "converter", "--help"],
                env=base_env, text=True, capture_output=True,
            )
            self.assertEqual(res_ausente.returncode, 2)
            self.assertIn("Ambiente dedicado do Rato indisponível", res_ausente.stderr)

            res_venv = subprocess.run(
                ["bash", str(wrapper), "converter", "--help"],
                env={**base_env, "VIRTUAL_ENV": str(raiz / "active_venv")},
                text=True, capture_output=True, check=True,
            )
            self.assertEqual(res_venv.stdout.strip(), "from-virtual-env")

            res_rato = subprocess.run(
                ["bash", str(wrapper), "converter", "--help"],
                env={
                    **base_env,
                    "VIRTUAL_ENV": str(raiz / "active_venv"),
                    "RATO_PYTHON": str(py_env),
                },
                text=True, capture_output=True, check=True,
            )
            self.assertEqual(res_rato.stdout.strip(), "from-rato-python")

            res_bad = subprocess.run(
                ["bash", str(wrapper), "--idioma", "pt", "converter", "--help"],
                env={**base_env, "RATO_PYTHON": str(py_incompativel)},
                text=True, capture_output=True,
            )
            self.assertEqual(res_bad.returncode, 2)
            self.assertIn("Ambiente Python incompatível", res_bad.stderr)
            self.assertIn("pypdf,PIL", res_bad.stderr)
            self.assertIn("RATO_PYTHON=", res_bad.stderr)

        with patch.dict(os.environ, {"RATO_PYTHON": "/tmp/custom-python"}):
            reloaded = importlib.reload(rato_toca)
            self.assertEqual(reloaded.PYTHON, "/tmp/custom-python")
        importlib.reload(rato_toca)
