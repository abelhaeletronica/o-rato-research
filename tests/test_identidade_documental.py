"""Identidade documental persistente (P6) sobre corpora sintéticos descartáveis."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import banco_rato
import converter
import documentos_rato
import pdf_texto
import indices_historicos
import roer
from identidade_documental import frontmatter, migracao, operacao, proveniencia, recuperacao
from identidade_documental.contrato import validar_doc_uid
from identidade_documental.proveniencia import Segmentador
from identidade_documental.producao import metadados_origem, uid_para_destino
from identidade_documental.projecao import assinatura_preservacao, projetar
from identidade_documental.registro import Registro
from identidade_documental.resolver import garantir_resolucao, observar, resolver_leitura

DIMS = 1024
JSONL_DIR = ".embeddings/ollama/bge-m3"
T0, T1, T2, T3 = ("2026-12-02T10:00:00", "2026-12-02T11:00:00",
                  "2026-12-02T12:00:00", "2026-12-02T13:00:00")
UID_A = "12345678-1234-4123-8123-123456789abc"
SEG = Segmentador(roer.quebrar_em_chunks, roer.CHUNK_MAX_WORDS, roer.CHUNK_OVERLAP)


def sha(texto: str) -> str:
    return hashlib.sha256(texto.encode()).hexdigest()


def texto_fonte(semente: str, paragrafos: int = 30, palavras: int = 110, comum: str = "barro") -> str:
    blocos = []
    for p in range(paragrafos):
        ps = [f"{semente}{p}x{i}" for i in range(palavras - 2)]
        blocos.append(" ".join(ps + [comum, f"marca{semente}{p}"]) + ".")
    return f"# Fonte {semente}\n\n" + "\n\n".join(blocos) + "\n"


def vetor(indice: int) -> list[float]:
    v = [0.001] * DIMS
    v[indice % DIMS] = 1.0
    return v


def com_uid(uid: str, texto: str) -> str:
    return documentos_rato.montar_markdown({"doc_uid": uid}, texto)


class Corpus:
    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="rato-p6-")
        base = Path(self._tmp.name)
        self.raiz = base / "corpus"
        (self.raiz / "rato").mkdir(parents=True)
        self.db = self.raiz / "rato" / "biblioteca_referencias.sqlite"
        self.trabalho = base / "trabalho"
        self.registro = base / "privado" / "identidades.jsonl"
        self.plano = base / "plano.json"
        conn = sqlite3.connect(self.db)
        banco_rato.criar_schema_fts(conn)
        conn.commit()
        conn.close()

    def fechar(self):
        self._tmp.cleanup()

    def escrever(self, rel: str, conteudo: str) -> Path:
        p = self.raiz / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(conteudo, encoding="utf-8")
        return p

    def mover(self, de: str, para: str) -> None:
        destino = self.raiz / para
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(self.raiz / de, destino)

    def corpo(self, rel: str) -> str:
        return documentos_rato.extrair_frontmatter((self.raiz / rel).read_text(encoding="utf-8"))[1]

    def leitura_para(self, fonte_rel: str, destino_rel: str, *, com_hash=True, params=None,
                     fonte_corpo: str | None = None) -> str:
        corpo = fonte_corpo if fonte_corpo is not None else self.corpo(fonte_rel)
        mx = (params or {}).get("max_palavras") or roer.CHUNK_MAX_WORDS
        ov = (params or {}).get("sobreposicao") or roer.CHUNK_OVERLAP
        chunks = roer.quebrar_em_chunks(corpo, mx, ov)
        meta = {"titulo": f"Leitura de {fonte_rel}", "tipo": "leitura-bruta",
                "arquivo-original": Path(fonte_rel).name, "chunks-processados": len(chunks),
                "palavras-por-chunk": [len(c.split()) for c in chunks], "papel": "leitura"}
        if com_hash:
            meta["fonte-conteudo-sha256"] = sha(corpo)
        if params:
            meta["segmentacao"] = params
        partes = "\n\n".join(f"---\n\n## Parte {i}\n\nLEITURA-BRUTA: movimento analitico {i}"
                             for i in range(1, len(chunks) + 1))
        md = documentos_rato.montar_markdown(meta, partes)
        self.escrever(destino_rel, md)
        return md

    def indexar(self, rel: str, *, tipo: str = "referencia", db: Path | None = None) -> int:
        conn = sqlite3.connect(db or self.db)
        try:
            corpo = self.corpo(rel)
            paragrafos = [p for p in corpo.split("\n\n") if p.strip()]
            chunks, atual, n = [], [], 0
            for p in paragrafos:
                w = len(p.split())
                if n + w > 650 and atual:
                    chunks.append("\n\n".join(atual))
                    atual, n = [], 0
                atual.append(p)
                n += w
            if atual:
                chunks.append("\n\n".join(atual))
            cur = conn.execute(
                "INSERT INTO documentos (caminho, titulo, tipo, hash, palavras, meta_json, atualizado_em) "
                "VALUES (?, ?, ?, ?, ?, '{}', '2026-12-01T00:00:00')",
                (rel, Path(rel).stem, tipo, sha(corpo), len(corpo.split())))
            banco_rato.substituir_chunks_documento(
                conn, documento_id=cur.lastrowid, caminho=rel, titulo=Path(rel).stem, tipo=tipo,
                chunks=chunks, hash_fn=sha)
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def jsonl(self, fonte_rel: str, partes: int, indice_vetor: int) -> Path:
        destino = self.raiz / JSONL_DIR / (Path(fonte_rel).stem + ".jsonl")
        destino.parent.mkdir(parents=True, exist_ok=True)
        linhas = [json.dumps({
            "caminho": fonte_rel, "titulo": Path(fonte_rel).stem, "parte": i, "tipo": "leitura-bruta",
            "provedor_embedding": "ollama", "modelo_embedding": "bge-m3",
            "texto": f"LEITURA-BRUTA {Path(fonte_rel).stem} parte {i}: ressonancia analitica",
            "embedding": vetor(indice_vetor + i)}) for i in range(1, partes + 1)]
        destino.write_text("\n".join(linhas) + "\n")
        return destino

    def conectar(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        return conn

    def hashes_jsonl(self) -> dict:
        base = self.raiz / JSONL_DIR
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(base.glob("*.jsonl"))} if base.exists() else {}


class Base(unittest.TestCase):
    def setUp(self):
        self.c = Corpus()
        self.addCleanup(self.c.fechar)
        self.c.escrever("textos-limpos/fonte-a.md", texto_fonte("a", comum="barro"))
        self.c.escrever("textos-limpos/fonte-b.md", texto_fonte("b", comum="estigmergia"))
        self.c.indexar("textos-limpos/fonte-a.md")
        self.c.indexar("textos-limpos/fonte-b.md")
        self.c.leitura_para("textos-limpos/fonte-a.md", "fichas/leituras-brutas/LEITURA_fonte-a.md")
        self.partes_a = len(roer.quebrar_em_chunks(self.c.corpo("textos-limpos/fonte-a.md")))
        self.c.jsonl("textos-limpos/fonte-a.md", self.partes_a, 10)
        self.c.jsonl("textos-limpos/fonte-b.md", 3, 100)

    def planear(self, **kw):
        reg, rel = migracao.planear(self.c.raiz, self.c.db, T0, segmentador=SEG, **kw)
        impressao = migracao.impressao_entrada(self.c.raiz, self.c.db, self.c.registro)
        migracao.gravar_plano(self.c.plano, reg, rel, impressao, T0)
        return reg, rel

    def aplicar(self, **kw):
        return migracao.aplicar(self.c.plano, self.c.raiz, self.c.db, self.c.registro, self.c.trabalho, **kw)

    def migrar(self, **kw):
        _, rel = self.planear(**kw)
        self.aplicar()
        return Registro.carregar(self.c.registro), rel

    def resolver(self, agora):
        rel = garantir_resolucao(self.c.raiz, self.c.registro, agora, forcar=True)
        operacao.sincronizar(self.c.raiz, self.c.db, registro=self.c.registro, agora=agora, reprojetar=True)
        return Registro.carregar(self.c.registro), rel

    def uid_em(self, reg, caminho):
        docs = [d for d in reg.por_localizacao(caminho) if d["localizacao"]["estado"] == "presente"]
        self.assertEqual(len(docs), 1, caminho)
        return docs[0]["doc_uid"]

    def buscar(self, consulta, vetor_consulta=None, **kw):
        conn = recuperacao.abrir_leitura(self.c.db)
        try:
            return recuperacao.buscar(conn, consulta, vetor_consulta=vetor_consulta,
                                      pasta_embeddings=self.c.raiz / JSONL_DIR, **kw)
        finally:
            conn.close()

    def tipos(self, rel):
        return [s["tipo"] for s in rel["sinalizacoes"]]


class Aceitacao(Base):
    def test_01_mover_renomear_preserva_identidade_e_busca(self):
        reg, _ = self.migrar()
        uid = self.uid_em(reg, "textos-limpos/fonte-a.md")
        self.c.mover("textos-limpos/fonte-a.md", "textos-limpos/autores/autor-renomeado.md")
        reg, _ = self.resolver(T1)
        doc = reg.get(uid)
        self.assertEqual(doc["localizacao"]["caminho"], "textos-limpos/autores/autor-renomeado.md")
        self.assertEqual(doc["localizacao"]["nivel"], "inferida")
        res = self.buscar("barro")
        self.assertTrue(res["textual"])
        self.assertEqual({r["doc_uid"] for r in res["textual"]}, {uid})
        self.assertEqual({r["caminho"] for r in res["textual"]}, {"textos-limpos/autores/autor-renomeado.md"})

    def test_02_editar_e_mover_com_uuid_e_aprovacao(self):
        self.migrar()
        self.c.escrever("textos-por-limpar/novo-texto.md", com_uid(UID_A, texto_fonte("n", paragrafos=5)))
        reg, _ = self.resolver(T1)
        self.assertEqual(self.uid_em(reg, "textos-por-limpar/novo-texto.md"), UID_A)
        p = self.c.raiz / "textos-por-limpar/novo-texto.md"
        p.write_text(p.read_text().replace("n0x1 ", "REVISTO "), encoding="utf-8")
        self.c.mover("textos-por-limpar/novo-texto.md", "textos-limpos/autor-novo-texto.md")
        reg, _ = self.resolver(T2)
        doc = reg.get(UID_A)
        self.assertEqual(doc["localizacao"], {"caminho": "textos-limpos/autor-novo-texto.md",
                                              "estado": "presente", "nivel": "confirmada"})
        tipos = [e["tipo"] for e in doc["eventos"]]
        self.assertIn("alteracao_conteudo", tipos)
        self.assertIn("aprovacao", tipos)
        self.assertEqual(doc["aprovacoes"][-1]["sha256_corpo"], doc["estados"][-1]["sha256_corpo"])

    def test_03_alteracao_sem_chamadas_de_rede(self):
        self.migrar()
        p = self.c.raiz / "textos-limpos/fonte-a.md"
        p.write_text(p.read_text().replace("a0x1 ", "ALTERADO "), encoding="utf-8")

        def proibido(*a, **k):
            raise AssertionError("tentativa de ligação de rede")

        with mock.patch.object(socket.socket, "connect", proibido), \
                mock.patch.object(socket, "create_connection", proibido):
            reg, rel = self.resolver(T1)
            res = self.buscar("barro", vetor_consulta=vetor(11))
        self.assertIn("alteracao_conteudo", [e["tipo"] for e in rel["eventos"]])
        avisos = [a for r in res["semantico"] for a in r["avisos"]]
        self.assertIn("A fonte atual difere do estado usado na leitura original.", avisos)

    def test_04_copia_com_uuid_sem_associacao_silenciosa(self):
        self.migrar()
        self.c.escrever("textos-por-limpar/original.md", com_uid(UID_A, texto_fonte("o", paragrafos=5)))
        reg, _ = self.resolver(T1)
        (self.c.raiz / "textos-limpos/copia.md").write_bytes(
            (self.c.raiz / "textos-por-limpar/original.md").read_bytes())
        reg, rel = self.resolver(T2)
        self.assertEqual(reg.get(UID_A)["localizacao"]["caminho"], "textos-por-limpar/original.md")
        self.assertIn("copia_com_uid_duplicado", self.tipos(rel))
        self.assertEqual(reg.por_localizacao("textos-limpos/copia.md"), [])
        self.c.mover("textos-por-limpar/original.md", "textos-limpos/outra.md")
        reg, rel = self.resolver(T3)
        self.assertEqual(reg.get(UID_A)["localizacao"]["estado"], "ambigua")
        self.assertIn("uid_duplicado", self.tipos(rel))

    def test_05_reconstrucao_reproduz_identidades(self):
        reg, _ = self.migrar()
        outro = self.c.raiz / "rato" / "reconstruido.sqlite"
        conn = sqlite3.connect(outro)
        banco_rato.criar_schema_fts(conn)
        conn.commit()
        conn.close()
        for rel in ("textos-limpos/fonte-b.md", "textos-limpos/fonte-a.md"):  # outra ordem de rowids
            self.c.indexar(rel, db=outro)

        def projetado(db):
            conn = sqlite3.connect(db)
            with conn:
                projetar(conn, reg)
            linhas = {tuple(r) for r in conn.execute(
                "SELECT d.caminho, l.doc_uid, l.papel_linha FROM p6_linhas l "
                "JOIN documentos d ON d.id = l.documento_id")}
            conn.close()
            return linhas

        self.assertEqual(projetado(self.c.db), projetado(outro))

    def test_06_fonte_ausente_continua_pesquisavel_com_aviso(self):
        self.migrar()
        (self.c.raiz / "textos-limpos/fonte-a.md").unlink()
        self.resolver(T1)
        res = self.buscar("barro OR estigmergia", vetor_consulta=vetor(11), limite=20)
        sem_a = [r for r in res["semantico"] if "fonte-a" in r["arquivo_jsonl"]]
        self.assertTrue(sem_a)
        self.assertTrue(any("Fonte textual indisponível" in a for a in sem_a[0]["avisos"]))
        self.assertTrue(any(r["natureza"] == "markdown_fonte" and r["avisos"] == [] for r in res["textual"]))

    def test_07_embeddings_e_textos_intactos(self):
        antes = self.c.hashes_jsonl()
        conn = self.c.conectar()
        original = assinatura_preservacao(conn)
        conn.close()
        self.migrar()
        self.c.mover("textos-limpos/fonte-b.md", "textos-limpos/b-movida.md")
        self.resolver(T1)
        self.buscar("barro", vetor_consulta=vetor(11))
        self.assertEqual(self.c.hashes_jsonl(), antes)
        conn = self.c.conectar()
        self.assertEqual(assinatura_preservacao(conn), original)
        conn.close()

    def test_08_canais_separados_sem_pontuacao_combinada(self):
        self.migrar()
        res = self.buscar("barro", vetor_consulta=vetor(12), limite=20)
        self.assertTrue(res["textual"] and res["semantico"])
        for r in res["textual"] + res["semantico"]:
            self.assertEqual(len([k for k in r if k.startswith(("bm25", "score"))]), 1)
        self.assertTrue(all(r["natureza"] == "leitura generativa" for r in res["semantico"]))
        for g in res["grupos"]:
            self.assertTrue(all(res["semantico"][i]["fonte_uid"] == g["fonte_uid"] for i in g["semantico"]))
            self.assertTrue(all(res["textual"][i]["doc_uid"] == g["fonte_uid"] for i in g["textual"]))

    def test_09_experimentais_distinguiveis(self):
        self.c.escrever("textos-limpos/exp-A.md", texto_fonte("a", comum="barro"))
        self.c.indexar("textos-limpos/exp-A.md")
        (self.c.raiz / "textos-limpos/exp-A.md").unlink()
        reg, _ = self.migrar(experimentais={"textos-limpos/exp-A.md": "variantes-exemplo.json"})
        exp = [d for d in reg if d.get("experimental")]
        self.assertEqual(len(exp), 1)
        self.assertNotEqual(exp[0]["doc_uid"], self.uid_em(reg, "textos-limpos/fonte-a.md"))
        self.assertFalse(any(r["experimental"] for r in self.buscar("barro", limite=50)["textual"]))
        com = self.buscar("barro", limite=50, incluir_experimentais=True)
        self.assertTrue(any(r["experimental"] for r in com["textual"]))

    def test_11_consultas_so_de_leitura_e_projecao_publicavel(self):
        reg, _ = self.migrar()
        self.c.mover("textos-limpos/fonte-b.md", "textos-limpos/b2.md")
        antes_reg = self.c.registro.read_bytes()
        antes_db = self.c.db.read_bytes()
        marcador = self.c.registro.with_name(self.c.registro.name + ".arvore")
        antes_marcador = marcador.read_bytes() if marcador.exists() else None
        reg_mem, rel = resolver_leitura(self.c.raiz, self.c.registro, T1)
        self.assertEqual(reg_mem.por_localizacao("textos-limpos/b2.md")[0]["localizacao"]["nivel"], "inferida")
        conn = recuperacao.abrir_leitura(self.c.db)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM p6_meta")
        conn.close()
        self.buscar("barro", vetor_consulta=vetor(11))
        self.assertEqual(self.c.registro.read_bytes(), antes_reg)
        self.assertEqual(self.c.db.read_bytes(), antes_db)
        self.assertEqual(marcador.read_bytes() if marcador.exists() else None, antes_marcador)
        # Filtro do chamador (MCP/publicador) decide o que é visível.
        res = self.buscar("barro", filtro=lambda c: False)
        self.assertTrue(res["textual"])
        self.assertTrue(all(r["caminho"] is None for r in res["textual"]))
        # Projeção publicável: só caminhos autorizados; sem sinalizações nem evidências privadas.
        self.c.escrever("textos-por-limpar/nao-aprovado.md", texto_fonte("p", paragrafos=4))
        reg, _ = self.resolver(T2)
        conn = sqlite3.connect(self.c.db)
        with conn:
            projetar(conn, reg, autorizado=lambda c: not c.startswith("textos-por-limpar/"), publicavel=True)
        caminhos = [r[0] for r in conn.execute(
            "SELECT caminho_atual FROM p6_documentos WHERE caminho_atual IS NOT NULL "
            "UNION SELECT caminho FROM p6_ocorrencias")]
        self.assertTrue(caminhos)
        self.assertFalse(any(c.startswith("textos-por-limpar/") for c in caminhos))
        self.assertEqual(conn.execute("SELECT count(*) FROM p6_sinalizacoes").fetchone()[0], 0)
        conn.close()
        alvo = self.c.raiz.parent / "segredo.md"
        alvo.write_text("segredo barro", encoding="utf-8")
        (self.c.raiz / "textos-limpos/link.md").symlink_to(alvo)
        obs, sinais = observar(self.c.raiz)
        self.assertNotIn("textos-limpos/link.md", [o.caminho for o in obs])
        self.assertIn("ficheiro_nao_regular", [s["tipo"] for s in sinais])
        for c in ("../fora.md", "/abs/fora.md", ".oculto/x.md", "textos-limpos/x.pdf"):
            self.assertFalse(recuperacao.autorizado(c), c)

    def test_12_interrupcao_recuperacao_e_coerencia(self):
        conn = self.c.conectar()
        original = assinatura_preservacao(conn)
        conn.close()
        reg, _ = self.planear()
        for ponto, esperado in (("preparado", "abortado"), ("antes_commit", "abortado"),
                                ("banco_confirmado", "concluido")):
            with self.subTest(ponto=ponto):
                with self.assertRaises(migracao.FalhaSimulada):
                    self.aplicar(falhar_em=ponto)
                if ponto == "banco_confirmado":
                    self.assertFalse(migracao.verificar_coerencia(self.c.trabalho)["coerente"])
                    with self.assertRaisesRegex(RuntimeError, "pendente"):
                        self.aplicar()
                self.assertEqual(migracao.recuperar(self.c.trabalho), esperado)
                coerencia = migracao.verificar_coerencia(self.c.trabalho)
                self.assertTrue(coerencia["coerente"], coerencia)
                conn = self.c.conectar()
                self.assertEqual(assinatura_preservacao(conn), original)
                tem_p6 = conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_meta'").fetchone()
                conn.close()
                if esperado == "abortado":
                    self.assertIsNone(tem_p6)
                    self.assertFalse(self.c.registro.exists())
                else:
                    self.assertEqual(Registro.carregar(self.c.registro).sha256(), reg.sha256())
        # Depois de concluída, o registo existe: o mesmo plano já não corresponde ao estado.
        with self.assertRaises(migracao.PlanoObsoleto):
            self.aplicar()
        self.assertEqual(migracao.reverter(self.c.trabalho), "revertido")
        self.assertTrue(migracao.verificar_coerencia(self.c.trabalho)["coerente"])
        conn = self.c.conectar()
        self.assertEqual(assinatura_preservacao(conn), original)
        conn.close()


class Plano(Base):
    def test_plano_recusado_se_corpus_indices_embeddings_ou_registo_mudarem(self):
        alteracoes = {
            "arvore": lambda: self.c.escrever("textos-limpos/novo.md", texto_fonte("q", paragrafos=2)),
            "banco": lambda: (self.c.escrever("rato/nota-fora-do-corpus.md", "nota"),
                              self.c.indexar("rato/nota-fora-do-corpus.md")),
            "embeddings": lambda: self.c.jsonl("textos-limpos/fonte-b.md", 4, 200),
            "registro": lambda: (self.c.registro.parent.mkdir(parents=True, exist_ok=True),
                                 self.c.registro.write_text("")),
        }
        for nome, alterar in alteracoes.items():
            with self.subTest(nome=nome):
                self.tearDown_corpus()
                self.planear()
                alterar()
                with self.assertRaisesRegex(migracao.PlanoObsoleto, nome):
                    self.aplicar()
                self.assertIsNone(migracao.ler_journal(self.c.trabalho))

    def tearDown_corpus(self):
        self.c.fechar()
        self.setUp()

    def test_plano_adulterado_e_recusado(self):
        self.planear()
        plano = json.loads(self.c.plano.read_text())
        plano["registro_jsonl"] = plano["registro_jsonl"].replace('"natureza":"markdown_fonte"',
                                                                  '"natureza":"outro"', 1)
        self.c.plano.write_text(json.dumps(plano))
        with self.assertRaisesRegex(migracao.PlanoObsoleto, "alterado"):
            self.aplicar()

    def test_plano_e_so_de_leitura(self):
        antes_db = self.c.db.read_bytes()
        antes_md = {p: p.read_bytes() for p in self.c.raiz.rglob("*.md")}
        self.planear()
        self.assertEqual(self.c.db.read_bytes(), antes_db)
        self.assertEqual({p: p.read_bytes() for p in self.c.raiz.rglob("*.md")}, antes_md)
        self.assertFalse(self.c.registro.exists())


class SemelhancaSoDiagnostica(Base):
    def test_caminho_com_conteudo_muito_diferente_fica_provavel_e_sinalizado(self):
        reg, _ = self.migrar()
        uid_b = self.uid_em(reg, "textos-limpos/fonte-b.md")
        (self.c.raiz / "textos-limpos/fonte-b.md").unlink()
        self.c.escrever("textos-limpos/fonte-b.md", texto_fonte("z", comum="outro"))
        reg, rel = self.resolver(T1)
        self.assertEqual(reg.get(uid_b)["localizacao"]["nivel"], "provavel")
        self.assertIn("possivel_reocupacao_de_caminho", self.tipos(rel))
        res = self.buscar("x", vetor_consulta=vetor(101), limite=3)
        self.assertTrue(res["semantico"])

    def test_edicao_e_movimento_sem_uid_nunca_sao_vinculados_por_semelhanca(self):
        reg, _ = self.migrar()
        uid_b = self.uid_em(reg, "textos-limpos/fonte-b.md")
        texto = (self.c.raiz / "textos-limpos/fonte-b.md").read_text().replace("b0x1 ", "EDITADO ")
        (self.c.raiz / "textos-limpos/fonte-b.md").unlink()
        self.c.escrever("textos-limpos/b-editada.md", texto)
        reg, rel = self.resolver(T1)
        self.assertEqual(reg.get(uid_b)["localizacao"]["estado"], "indisponivel")
        novo = reg.get(self.uid_em(reg, "textos-limpos/b-editada.md"))
        self.assertNotEqual(novo["doc_uid"], uid_b)
        sugestao = [s for s in rel["sinalizacoes"] if s["tipo"] == "possivel_movimento_com_edicao"]
        self.assertEqual(sugestao[0]["candidatos"][0]["doc_uid"], uid_b)

    def test_migracao_nao_atribui_estado_anterior_por_semelhanca(self):
        self.c.escrever("textos roidos/fonte-a.md", texto_fonte("a", paragrafos=29, comum="barro"))
        self.c.indexar("textos roidos/fonte-a.md")
        (self.c.raiz / "textos roidos/fonte-a.md").unlink()
        reg, rel = self.migrar()
        atual = reg.get(self.uid_em(reg, "textos-limpos/fonte-a.md"))
        self.assertNotIn("textos roidos/fonte-a.md", [o["caminho"] for o in atual["ocorrencias"]])
        historicos = [d for d in reg if d["localizacao"]["caminho"] == "textos roidos/fonte-a.md"]
        self.assertEqual(len(historicos), 1)
        rel_diag = historicos[0]["relacoes"][0]
        self.assertEqual((rel_diag["tipo"], rel_diag["relacao_nivel"]), ("possivel_estado_anterior_de", "provavel"))
        self.assertIn("historica_separada_mesmo_nome", rel["linhas"])

    def test_movimento_ambiguo_sinalizado_sem_interromper(self):
        reg, _ = self.migrar()
        uid = self.uid_em(reg, "textos-limpos/fonte-b.md")
        dados = (self.c.raiz / "textos-limpos/fonte-b.md").read_text()
        (self.c.raiz / "textos-limpos/fonte-b.md").unlink()
        self.c.escrever("textos-limpos/b1.md", dados)
        self.c.escrever("textos-limpos/b2.md", dados)
        reg, rel = self.resolver(T1)
        self.assertEqual(reg.get(uid)["localizacao"]["estado"], "ambigua")
        self.assertIn("correspondencia_ambigua", self.tipos(rel))
        self.assertTrue(self.buscar("barro")["textual"])


class Proveniencia(Base):
    def test_niveis_de_ancora(self):
        corpo = self.c.corpo("textos-limpos/fonte-a.md")
        estado = proveniencia.EstadoFonte("fonte", sha(corpo), corpo=corpo)
        ler = lambda rel: frontmatter.ler_texto((self.c.raiz / rel).read_text())[0]  # noqa: E731
        self.c.leitura_para("textos-limpos/fonte-a.md", "fichas/leituras-brutas/L1.md",
                            params={"max_palavras": 400, "sobreposicao": 40})
        self.c.leitura_para("textos-limpos/fonte-a.md", "fichas/leituras-brutas/L3.md", com_hash=False)
        r1 = proveniencia.avaliar_leitura(ler("fichas/leituras-brutas/L1.md"), [estado], SEG)
        r2 = proveniencia.avaliar_leitura(ler("fichas/leituras-brutas/LEITURA_fonte-a.md"), [estado], SEG)
        r3 = proveniencia.avaliar_leitura(ler("fichas/leituras-brutas/L3.md"), [estado], SEG)
        self.assertEqual((r1["relacao_nivel"], r1["ancora_nivel"]), ("confirmada", "confirmada"))
        self.assertEqual((r2["relacao_nivel"], r2["ancora_nivel"]), ("confirmada", "inferida"))
        self.assertEqual((r3["relacao_nivel"], r3["ancora_nivel"]), ("provavel", "provavel"))
        self.assertFalse(proveniencia.trecho_ancorado(r3, estado, 2, SEG)["precisa"])

    def test_caminho_reocupado_torna_ligacao_legada_ambigua(self):
        reg, _ = self.migrar()
        self.c.mover("textos-limpos/fonte-b.md", "textos-limpos/b-nova-casa.md")
        self.c.escrever("textos-limpos/fonte-b.md", texto_fonte("z", comum="outro"))
        self.resolver(T1)
        res = self.buscar("x", vetor_consulta=vetor(101), limite=3)
        ligacoes = {r["ligacao_fonte_nivel"] for r in res["semantico"] if "fonte-b" in r["arquivo_jsonl"]}
        self.assertEqual(ligacoes, {"ambigua"})


class HashIntegralSemDocUid(unittest.TestCase):
    def test_semantica_explicita(self):
        original = b"---\ntitle: X\nfonte-sha256: abc\n---\n\nCorpo.\n"
        inscrito = b"---\ndoc_uid: " + UID_A.encode() + b"\ntitle: X\nfonte-sha256: abc\n---\n\nCorpo.\n"
        h = hashlib.sha256(original).hexdigest()
        self.assertEqual(frontmatter.hash_integral_confere(original, h), "integral")
        self.assertEqual(frontmatter.hash_integral_confere(inscrito, h), "integral_sem_doc_uid")
        alterado = inscrito.replace(b"Corpo.", b"Outro.")
        self.assertIsNone(frontmatter.hash_integral_confere(alterado, h))
        duplo = inscrito.replace(b"title", b"doc_uid: " + UID_A.encode() + b"\ntitle")
        self.assertIsNone(frontmatter.sha256_sem_doc_uid(duplo))
        no_corpo = original + b"doc_uid: " + UID_A.encode() + b"\n"
        self.assertEqual(frontmatter.sha256_sem_doc_uid(no_corpo), None)


class Produtores(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_metadados_de_origem_sem_caminho_absoluto(self):
        pdf = self.tmp / "fontes" / "PDF" / "obra.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF-1.4 teste")
        novo = metadados_origem({"author": "A"}, pdf, "f" * 64, novo=True)
        self.assertEqual(list(novo)[0], "doc_uid")
        validar_doc_uid(novo["doc_uid"])
        self.assertNotIn("fonte", novo)
        self.assertEqual(novo["fonte-original"], {"nome": "obra.pdf", "bytes": 14, "sha256": "f" * 64})
        self.assertNotIn(str(self.tmp), json.dumps(novo))
        # Reconversão: conserva identidade; documento histórico não ganha doc_uid nem perde `fonte`.
        existente = metadados_origem({"doc_uid": UID_A, "fonte-original": {}}, pdf, "e" * 64, novo=False)
        self.assertEqual(existente["doc_uid"], UID_A)
        historico = metadados_origem({"fonte": "/antigo/obra.pdf"}, pdf, "e" * 64, novo=False)
        self.assertNotIn("doc_uid", historico)
        self.assertEqual(historico["fonte"], str(pdf.resolve()))

    def test_converter_novo_documento_nasce_com_identidade(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("fixt_pdf", Path(__file__).with_name("test_pdf_texto.py"))
        fixt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixt)

        raiz = self.tmp
        pdf = raiz / "fontes" / "PDF" / "obra.pdf"
        pdf.parent.mkdir(parents=True)
        fixt.criar_pdf(pdf, fixt.MAPA)
        md = raiz / "textos-por-limpar" / "obra.md"
        md.parent.mkdir()

        def gerar(_pdf, candidato, _args):
            candidato.write_text("# Texto\n\nABé\n")
            estrutura = candidato.parent / "doc.json"
            estrutura.write_text(json.dumps({"pages": {"1": {}}, "texts": [
                {"text": "ABé", "prov": [{"page_no": 1}]}]}))
            converter.publicar_evidencia(candidato, estrutura)
            return "ok", ""

        with mock.patch.object(converter, "_converter_docling", side_effect=gerar):
            status, detalhe = converter.converter_pdf(pdf, md, SimpleNamespace(forcar=False))
        self.assertEqual(status, "ok", detalhe)
        meta, _ = documentos_rato.extrair_frontmatter(md.read_text())
        uid = validar_doc_uid(meta["doc_uid"])
        self.assertNotIn("fonte", meta)
        self.assertNotIn(str(raiz), md.read_text())
        self.assertEqual(meta["fonte-original"]["sha256"], pdf_texto.sha256(pdf))
        # O PDF é reencontrado pelo hash mesmo depois de movido e renomeado.
        self.assertEqual(pdf_texto.localizar_pdf(md, meta, raiz), pdf)
        movido = raiz / "fontes" / "PDF" / "autores" / "renomeado.pdf"
        movido.parent.mkdir()
        pdf.rename(movido)
        self.assertEqual(pdf_texto.localizar_pdf(md, meta, raiz), movido)
        shutil.copy(movido, raiz / "fontes" / "PDF" / "copia.pdf")
        with self.assertRaisesRegex(pdf_texto.PDFInseguro, "ambigua"):
            pdf_texto.localizar_pdf(md, meta, raiz)
        # Reconversão forçada conserva a identidade.
        with mock.patch.object(converter, "_converter_docling", side_effect=gerar):
            status, detalhe = converter.converter_pdf(movido, md, SimpleNamespace(forcar=True))
        self.assertEqual(status, "ok", detalhe)
        self.assertEqual(documentos_rato.extrair_frontmatter(md.read_text())[0]["doc_uid"], uid)

    def test_pdf_declarado_alterado_e_recusado(self):
        pdf = self.tmp / "fontes" / "PDF" / "obra.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF-1.4 a")
        meta = {"fonte-original": {"nome": "obra.pdf", "bytes": 10, "sha256": "0" * 64}}
        with self.assertRaisesRegex(pdf_texto.PDFInseguro, "ausente ou alterado"):
            pdf_texto.localizar_pdf(self.tmp / "x.md", meta, self.tmp)

    def test_uid_para_destino(self):
        novo = self.tmp / "novo.md"
        self.assertIsNotNone(validar_doc_uid(uid_para_destino(novo)))
        novo.write_text(com_uid(UID_A, "Corpo"))
        self.assertEqual(uid_para_destino(novo), UID_A)
        historico = self.tmp / "historico.md"
        historico.write_text("---\ntitulo: X\n---\n\nCorpo")
        self.assertIsNone(uid_para_destino(historico))


class RoerIdentidade(unittest.TestCase):
    """Roer: identidade dos derivados, assinaturas históricas e atualidade legada."""

    def setUp(self):
        self.raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fonte = self.raiz / "entrada" / "intro.md"
        self.fonte.parent.mkdir(parents=True)
        self.fonte.write_text(com_uid(UID_A, "Fonte inicial com texto suficiente."))
        self.leituras, self.fichas = self.raiz / "leituras", self.raiz / "fichas"
        self.leitura = self.leituras / "LEITURA_intro.md"
        self.ficha = self.fichas / "FICHA_intro.md"
        self.enterContext(mock.patch.object(roer, "verificar_markdown", return_value=False))
        self.enterContext(mock.patch.object(roer, "validar_leitura_bruta"))
        self.leitor = self.enterContext(mock.patch.object(roer, "resumir_chunk", return_value=("Leitura", [])))
        self.enterContext(mock.patch.object(roer, "consolidar_resumos", return_value=("Ficha", [])))

    def executar(self, **kwargs):
        return roer.processar_documento(self.fonte, self.fichas, self.leituras, "fake",
                                        indexar_sqlite=False,
                                        ficha_generativa_legada=True, **kwargs)

    def meta(self, p):
        return documentos_rato.extrair_frontmatter(p.read_text())[0]

    def test_derivados_novos_nascem_com_identidade_e_proveniencia(self):
        self.assertEqual(self.executar()["status"], "ok")
        leitura, ficha = self.meta(self.leitura), self.meta(self.ficha)
        validar_doc_uid(leitura["doc_uid"])
        validar_doc_uid(ficha["doc_uid"])
        self.assertNotEqual(leitura["doc_uid"], ficha["doc_uid"])
        self.assertEqual(leitura["fonte-doc"], UID_A)
        self.assertEqual(leitura["segmentacao"], {"max_palavras": roer.CHUNK_MAX_WORDS,
                                                  "sobreposicao": roer.CHUNK_OVERLAP})
        # Regeneração forçada conserva as identidades; a assinatura da ficha continua válida.
        self.assertEqual(self.executar(forcar=True)["status"], "ok")
        self.assertEqual(self.meta(self.leitura)["doc_uid"], leitura["doc_uid"])
        self.assertEqual(self.meta(self.ficha)["doc_uid"], ficha["doc_uid"])

    def test_assinatura_historica_inalterada_e_doc_uid_fora_da_assinatura(self):
        meta = {"titulo": "Ficha", "tipo": "ficha", "modelo": "m"}
        self.assertEqual(roer._assinatura_meta_ficha(meta),
                         roer._assinatura_meta_ficha({**meta, "doc_uid": UID_A}))
        self.assertEqual(roer._assinatura_meta_ficha(meta),
                         hashlib.sha256(json.dumps(meta, ensure_ascii=False, sort_keys=True)
                                        .encode()).hexdigest())

    def test_derivado_historico_sem_doc_uid_nao_e_inscrito(self):
        self.assertEqual(self.executar()["status"], "ok")
        for p in (self.leitura, self.ficha):
            p.write_text("".join(l for l in p.read_text().splitlines(keepends=True)
                                 if not l.startswith("doc_uid:")))
        self.assertEqual(self.executar(forcar=True)["status"], "ok")
        self.assertNotIn("doc_uid", self.meta(self.leitura))
        self.assertNotIn("doc_uid", self.meta(self.ficha))

    def test_hash_integral_legado_tolera_so_a_inscricao_do_doc_uid(self):
        self.fonte.write_text("---\ntitle: Intro\n---\n\nFonte inicial com texto suficiente.")
        self.assertEqual(self.executar()["status"], "ok")
        for p in (self.leitura, self.ficha):   # derivados legados: só hash integral da fonte
            p.write_text("".join(l for l in p.read_text().splitlines(keepends=True)
                                 if not l.startswith("fonte-conteudo-sha256:")))
        self.fonte.write_text(f"---\ndoc_uid: {UID_A}\ntitle: Intro\n---\n\nFonte inicial com texto suficiente.")
        self.assertEqual(self.executar()["estado_integridade"], "pulado")
        self.fonte.write_text(f"---\ndoc_uid: {UID_A}\ntitle: Outro\n---\n\nFonte inicial com texto suficiente.")
        r = self.executar()
        self.assertEqual(r["estado_integridade"], "incompleto")
        self.assertIn("desatualizado", r["causa"])
        self.leitor.assert_called_once()


class AcessoAposIdentificadores(unittest.TestCase):
    """Leituras, registos canónicos e diagnósticos continuam acessíveis."""

    def test_registros_e_leitura_aceitam_inscricao_de_doc_uid(self):
        import roer
        import registros_roer

        raiz = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fonte = raiz / "fonte.md"
        fonte.write_text("---\ntitle: X\n---\n\nCorpo da fonte.\n")
        antes = registros_roer.RegistrosRoer(raiz / "reg", fonte).pasta
        leitura = raiz / "LEITURA_fonte.md"
        leitura.write_text(documentos_rato.montar_markdown(
            {"arquivo-original": "fonte.md", "fonte-sha256": hashlib.sha256(fonte.read_bytes()).hexdigest(),
             "tipo": "leitura-bruta", "chunks-processados": 1, "papel": "leitura"},
            "---\n\n## Parte 1\n\nLEITURA-BRUTA:\nMOVIMENTO: [Parte 1] texto.\n"
            "CONCEITOS-ESTRUTURANTES: [Parte 1] conceito.\nZONAS-DENSAS: [Parte 1] zona.\n"
            "REFERÊNCIAS: [Parte 1] autor.\nPALAVRAS-CHAVE: ensaio\n"))
        roer.validar_leitura_bruta(leitura.read_text(), fonte)
        fonte.write_text(f"---\ndoc_uid: {UID_A}\ntitle: X\n---\n\nCorpo da fonte.\n")
        self.assertEqual(registros_roer.RegistrosRoer(raiz / "reg", fonte).pasta, antes)
        roer.validar_leitura_bruta(leitura.read_text(), fonte)
        fonte.write_text(f"---\ndoc_uid: {UID_A}\ntitle: Y\n---\n\nCorpo da fonte.\n")
        with self.assertRaises(ValueError):
            roer.validar_leitura_bruta(leitura.read_text(), fonte)


class Farejar(Base):
    def test_farejar_sem_registo_nao_muda_comportamento_e_com_registo_resolve(self):
        import farejar

        args = SimpleNamespace(db=self.c.db, lista_arquivos=None, pasta=self.c.raiz / "textos-limpos",
                               embedding="")
        cwd = os.getcwd()
        os.chdir(self.c.raiz)
        self.addCleanup(os.chdir, cwd)
        args.pasta = Path("textos-limpos")
        farejar.cmd_indexar(args)   # sem registo: comportamento anterior
        conn = self.c.conectar()
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='p6_meta'").fetchone())
        conn.close()
        reg, _ = self.migrar()
        # Registo no local operacional da biblioteca.
        operacional = operacao.caminho_registro(self.c.raiz)
        operacional.parent.mkdir(parents=True)
        shutil.copy(self.c.registro, operacional)
        uid = self.uid_em(reg, "textos-limpos/fonte-b.md")
        self.c.mover("textos-limpos/fonte-b.md", "textos-limpos/autor-b.md")
        farejar.cmd_indexar(args)
        conn = self.c.conectar()
        caminhos = [r[0] for r in conn.execute("SELECT caminho FROM documentos WHERE caminho LIKE '%b.md'")]
        linha = conn.execute("SELECT l.doc_uid FROM p6_linhas l JOIN documentos d ON d.id=l.documento_id "
                             "WHERE d.caminho = 'textos-limpos/autor-b.md'").fetchone()
        conn.close()
        self.assertEqual(caminhos, ["textos-limpos/autor-b.md"])  # movida, sem linha duplicada
        self.assertEqual(linha[0], uid)


class Aprovacao(Base):
    """textos-por-limpar fora dos índices; indexação automática dos aprovados."""

    def setUp(self):
        super().setUp()
        cwd = os.getcwd()
        os.chdir(self.c.raiz)
        self.addCleanup(os.chdir, cwd)

    def caminhos(self):
        conn = self.c.conectar()
        try:
            return {r[0] for r in conn.execute("SELECT caminho FROM documentos")}
        finally:
            conn.close()

    def test_textos_por_limpar_nunca_indexados(self):
        import farejar

        self.c.escrever("textos-por-limpar/pendente.md", texto_fonte("p", comum="pendente"))
        args = SimpleNamespace(db=self.c.db, lista_arquivos=None, pasta=Path("."), embedding="")
        farejar.cmd_indexar(args)
        lista = self.c.raiz / "lista.json"
        lista.write_text(json.dumps(["textos-por-limpar/pendente.md"]))
        farejar.cmd_indexar(SimpleNamespace(db=self.c.db, lista_arquivos=lista, pasta=None, embedding=""))
        self.assertFalse(any("textos-por-limpar" in c for c in self.caminhos()))
        conn = self.c.conectar()
        self.assertEqual(conn.execute("SELECT count(*) FROM passagens_fts WHERE passagens_fts MATCH 'pendente'")
                         .fetchone()[0], 0)
        conn.close()
        with self.assertRaises(ValueError):
            farejar.inserir_documento(self.c.conectar(), farejar.ler_documento(
                Path("textos-por-limpar/pendente.md")), None)
        with self.assertRaises(ValueError):
            indices_historicos.indexar_chunks_sqlite({"caminho": "textos-por-limpar/pendente.md", "titulo": "p",
                                        "corpo": "x", "meta": {}}, ["x"], self.c.db)
        self.assertNotIn("textos-por-limpar/pendente.md", self.caminhos())

    def test_roer_recusa_pasta_nao_aprovada_antes_de_gerar(self):
        self.c.escrever("textos-por-limpar/pendente.md", texto_fonte("p"))
        with mock.patch.object(roer, "processar_documento", side_effect=AssertionError("gerou")) as gerar, \
                mock.patch("sys.argv", ["roer.py", "--pasta", "textos-por-limpar", "--saida", "fichas/f",
                                        "--leituras", "fichas/l", "--sem-embeddings"]), \
                self.assertRaises(SystemExit):
            roer.main()
        gerar.assert_not_called()

    def test_indexacao_automatica_sob_demanda_dos_aprovados(self):
        import arrumar
        import farejar

        db = Path("rato/biblioteca_referencias.sqlite")
        self.c.escrever("textos-por-limpar/pendente.md", texto_fonte("p", comum="pendente"))
        self.c.escrever("textos-limpos/nova.md", texto_fonte("n", comum="aprovada"))
        with mock.patch.object(farejar, "gerar_embedding", side_effect=AssertionError("API")), \
                mock.patch.object(farejar, "embedding_ollama", side_effect=AssertionError("rede")), \
                mock.patch.object(farejar.requests, "post", side_effect=AssertionError("rede")):
            r1 = arrumar.atualizar_aprovados(db)
            r2 = arrumar.atualizar_aprovados(db)
            self.assertIsNone(arrumar.atualizar_aprovados(Path("outro.sqlite")))  # só o índice ativo
            self.c.escrever("textos-limpos/nova.md", texto_fonte("n2", comum="revista"))
            r3 = arrumar.atualizar_aprovados(db)
        self.assertEqual(r1["indexado"], 1)
        self.assertEqual(r2, {"atualizado": False})
        self.assertEqual(r3["atualizado"], 1)
        self.assertIn("textos-limpos/nova.md", self.caminhos())
        self.assertFalse(any("textos-por-limpar" in c for c in self.caminhos()))
        conn = self.c.conectar()
        self.assertEqual(conn.execute("SELECT count(*) FROM chunks WHERE embedding_json IS NOT NULL").fetchone()[0], 0)
        conn.close()

    def test_busca_local_so_encontra_novo_apos_arrumar(self):
        import arrumar
        import farejar

        self.c.escrever("textos-limpos/nova.md", texto_fonte("n", comum="aprovadissima"))
        args = SimpleNamespace(db=Path("rato/biblioteca_referencias.sqlite"), busca="palavras", limite=5)
        arrumar.atualizar_aprovados(args.db)
        self.c.escrever("textos-limpos/segunda.md", texto_fonte("segunda", comum="pendenteagora"))
        self.assertFalse(farejar.buscar_por_modo(args, "pendenteagora")["palavras"])
        self.assertNotIn("textos-limpos/segunda.md", self.caminhos())
        arrumar.atualizar_aprovados(args.db)
        self.assertTrue(farejar.buscar_por_modo(args, "pendenteagora")["palavras"])
        res = farejar.buscar_por_modo(args, "aprovadissima")
        self.assertTrue(any("nova.md" in str(dict(r).get("caminho", "")) for r in res["palavras"]))

    def test_aprovacao_sobrevive_a_movimento_posterior(self):
        self.c.escrever("textos-por-limpar/c.md", com_uid(UID_A, texto_fonte("c")))
        self.migrar()
        self.c.mover("textos-por-limpar/c.md", "textos-limpos/c.md")
        reg, _ = self.resolver("2026-12-02T10:00:00")
        h = reg.get(UID_A)["aprovacoes"][-1]["sha256_corpo"]
        self.c.mover("textos-limpos/c.md", "textos-limpos/autores/c.md")
        reg, _ = self.resolver("2026-12-02T11:00:00")
        self.assertEqual(reg.get(UID_A)["aprovacoes"][-1]["sha256_corpo"], h)
        self.assertEqual(reg.get(UID_A)["localizacao"]["caminho"], "textos-limpos/autores/c.md")


class DecisoesRecuperacao(Base):
    """Duplicado de estado (caso real anonimizado): fora da recuperação habitual, sem eliminar."""

    def setUp(self):
        super().setUp()
        corpo = texto_fonte("duplicado", comum="vazio")
        self.c.escrever("textos-limpos/am.md", documentos_rato.montar_markdown({"excerto": "a b"}, corpo))
        self.c.escrever("textos-limpos/am-limpo.md", documentos_rato.montar_markdown({"excerto": "a\nb"}, corpo))
        self.c.indexar("textos-limpos/am.md")
        self.c.indexar("textos-limpos/am-limpo.md")
        self.dec = {"formato": 1, "recuperacao": [{
            "caminho": "textos-limpos/am.md", "habitual": False, "motivo": "duplicado; preferir -limpo",
            "equivalente_caminho": "textos-limpos/am-limpo.md"}]}

    def test_duplicado_fora_dos_resultados_habituais_com_relacao_confirmada(self):
        reg, rel = self.migrar(decisoes=self.dec)
        uid, alvo = self.uid_em(reg, "textos-limpos/am.md"), self.uid_em(reg, "textos-limpos/am-limpo.md")
        self.assertEqual(rel["decisoes_aplicadas"][0]["equivalente"], alvo)
        r = next(r for r in reg.get(uid)["relacoes"] if r["tipo"] == "mesmo_estado_que")
        self.assertEqual((r["alvo"], r["relacao_nivel"]), (alvo, "confirmada"))
        habituais = {x["caminho"] for x in self.buscar("vazio", limite=50)["textual"]}
        self.assertIn("textos-limpos/am-limpo.md", habituais)
        self.assertNotIn("textos-limpos/am.md", habituais)
        todos = {x["caminho"] for x in self.buscar("vazio", limite=50, incluir_nao_habituais=True)["textual"]}
        self.assertIn("textos-limpos/am.md", todos)
        self.assertTrue((self.c.raiz / "textos-limpos/am.md").is_file())

    def test_decisao_recusada_se_corpos_diferem(self):
        self.c.escrever("textos-limpos/am-limpo.md", texto_fonte("outro", comum="vazio"))
        with self.assertRaises(migracao.DecisaoInvalida):
            self.planear(decisoes=self.dec)

    def test_decisao_deixa_de_valer_se_o_equivalente_mudar(self):
        reg, _ = self.migrar(decisoes=self.dec)
        self.c.escrever("textos-limpos/am-limpo.md", texto_fonte("revisto", comum="vazio"))
        reg, _ = self.resolver("2026-12-02T12:00:00")
        conn = self.c.conectar()
        hab = conn.execute("SELECT habitual FROM p6_documentos WHERE caminho_atual = 'textos-limpos/am.md'").fetchone()[0]
        conn.close()
        self.assertEqual(hab, 1)   # preferir duplicados a ocultar texto

    def test_leitura_da_fonte_nao_habitual_aponta_equivalente(self):
        self.c.leitura_para("textos-limpos/am.md", "fichas/leituras-brutas/LEITURA_am.md")
        self.c.jsonl("textos-limpos/am.md", len(roer.quebrar_em_chunks(self.c.corpo("textos-limpos/am.md"))), 300)
        self.migrar(decisoes=self.dec)
        res = self.buscar("x", vetor_consulta=vetor(301), limite=1)["semantico"]
        self.assertEqual(res[0]["caminho_fonte_equivalente"], "textos-limpos/am-limpo.md")


class EstadoPreservadoExato(Base):
    def test_igualdade_exata_com_estado_preservado_eleva_para_inferida(self):
        self.c.escrever("antigos/fonte-a.md", texto_fonte("a-velho", comum="barro"))
        self.c.indexar("antigos/fonte-a.md")
        corpo_velho = self.c.corpo("antigos/fonte-a.md")
        (self.c.raiz / "antigos/fonte-a.md").unlink()
        reg, rel = self.planear(estados_preservados=[{"nome_fonte": "fonte-a.md", "sha256_corpo": sha(corpo_velho),
                                                      "corpo": corpo_velho, "origem": "bak"}])
        self.assertEqual(rel["linhas"].get("historica_separada_estado_preservado"), 1)
        rels = [r for d in reg for r in d["relacoes"] if r["tipo"] == "possivel_estado_anterior_de"]
        self.assertEqual(rels[0]["relacao_nivel"], "inferida")
        reg2, rel2 = self.planear()
        self.assertEqual(rel2["linhas"].get("historica_separada_mesmo_nome"), 1)
        self.assertEqual([r for d in reg2 for r in d["relacoes"]
                          if r["tipo"] == "possivel_estado_anterior_de"][0]["relacao_nivel"], "provavel")


class RatoIdConflitante(Base):
    """Duas obras para o mesmo documento (caso real anonimizado): nunca se escolhe pela ordem."""

    def setUp(self):
        super().setUp()
        corpo_antigo = texto_fonte("a-antigo", comum="barro")
        self.c.escrever("textos roidos/fonte-a.md", corpo_antigo)
        rid_antigo = self.c.indexar("textos roidos/fonte-a.md")
        (self.c.raiz / "textos roidos/fonte-a.md").unlink()
        conn = self.c.conectar()
        conn.execute("CREATE TABLE IF NOT EXISTS obras (id INTEGER PRIMARY KEY, rato_id TEXT NOT NULL UNIQUE, "
                     "criado_em TEXT NOT NULL, atualizado_em TEXT NOT NULL)")
        for col in ("obra_id INTEGER",):
            try:
                conn.execute(f"ALTER TABLE documentos ADD COLUMN {col}")
            except sqlite3.OperationalError:
                pass
        conn.execute("INSERT INTO obras VALUES (1, 'rto_a', 't', 't'), (2, 'rto_b', 't', 't')")
        conn.execute("UPDATE documentos SET obra_id = 2 WHERE caminho = 'textos-limpos/fonte-a.md'")
        conn.execute("UPDATE documentos SET obra_id = 1 WHERE id = ?", (rid_antigo,))
        conn.commit()
        conn.close()

    def test_rato_ids_da_mesma_obra_ficam_equivalentes_sem_escolha(self):
        # Linha histórica com hash diferente: associada pela convenção autor-titulo.
        reg, rel = self.planear()
        doc = reg.get(self.uid_em(reg, "textos-limpos/fonte-a.md"))
        self.assertIsNone(doc["rato_id"])
        self.assertEqual(doc["rato_ids_equivalentes"], ["rto_a", "rto_b"])
        self.assertNotIn("rato_id_conflitante", self.tipos(rel))      # nada a pedir ao investigador
        hist = next(d for d in reg if d["localizacao"]["caminho"] == "textos roidos/fonte-a.md")
        r = next(r for r in hist["relacoes"] if r["tipo"] == "referencia_textual_atual")
        self.assertEqual((r["alvo"], r["estado_igual_demonstrado"]), (doc["doc_uid"], False))
        dec = {"formato": 1, "rato_id": [{"caminho": "textos-limpos/fonte-a.md", "rato_id": "rto_a",
                                          "motivo": "identificador canónico escolhido"}]}
        reg, _ = self.planear(decisoes=dec)
        doc = reg.get(self.uid_em(reg, "textos-limpos/fonte-a.md"))
        self.assertEqual(doc["rato_id"], "rto_a")
        self.assertEqual(doc["rato_ids_equivalentes"], ["rto_a", "rto_b"])
        with self.assertRaises(migracao.DecisaoInvalida):
            self.planear(decisoes={"formato": 1, "rato_id": [{"caminho": "textos-limpos/fonte-a.md",
                                                              "rato_id": "rto_inventado", "motivo": "x"}]})


class ConvencaoAutorTitulo(Base):
    """Obra e documento atual pela convenção autor-titulo; estado verificado à parte."""

    def test_chave_obra(self):
        from identidade_documental.contrato import candidata_referencia, chave_obra
        self.assertEqual(chave_obra("textos roidos/Bois-Guide-limpo.md"), "bois-guide")
        self.assertEqual(chave_obra("FICHA_bois-guide-docling-limpo.md"), "bois-guide")
        self.assertEqual(chave_obra("x/bois-guide.bak-catalogar-20260825-183018.md"), "bois-guide")
        self.assertEqual(chave_obra("bois-guide-limpo-postexto.md"), "bois-guide-limpo-postexto")
        self.assertNotEqual(chave_obra("autor-x-A.md"), chave_obra("autor-x.md"))
        self.assertFalse(candidata_referencia("textos-limpos/postextos/a.md"))

    def test_historico_com_hash_diferente_associado_ao_atual_e_recuperavel(self):
        self.c.escrever("textos roidos/fonte-b-limpo.md", texto_fonte("b-antigo", comum="estigmergia"))
        self.c.indexar("textos roidos/fonte-b-limpo.md")
        (self.c.raiz / "textos roidos/fonte-b-limpo.md").unlink()
        reg, rel = self.planear()
        atual = self.uid_em(reg, "textos-limpos/fonte-b.md")
        hist = next(d for d in reg if d["localizacao"]["caminho"] == "textos roidos/fonte-b-limpo.md")
        r = next(r for r in hist["relacoes"] if r["tipo"] == "referencia_textual_atual")
        self.assertEqual(r["alvo"], atual)
        self.assertEqual(r["relacao_nivel"], "inferida")
        self.assertFalse(r["estado_igual_demonstrado"])
        self.assertEqual(rel["associacao_obras"]["associados"], 1)

    def test_leitura_com_estado_nao_demonstrado_liga_ao_atual_com_ressalva(self):
        # Leitura gerada sobre um texto que entretanto foi revisto (hash e segmentação divergem).
        antigo = texto_fonte("c-antigo", comum="terra")
        self.c.escrever("textos-limpos/c-limpo.md", texto_fonte("c-revisto", comum="terra", paragrafos=40))
        self.c.leitura_para("textos-limpos/c-limpo.md", "fichas/leituras-brutas/LEITURA_c.md",
                            fonte_corpo=antigo)
        reg, rel = self.planear()
        leitura = reg.get(self.uid_em(reg, "fichas/leituras-brutas/LEITURA_c.md"))
        ref = next(r for r in leitura["relacoes"] if r["tipo"] == "referencia_textual_atual")
        self.assertEqual(ref["alvo"], self.uid_em(reg, "textos-limpos/c-limpo.md"))
        self.assertFalse(ref["estado_igual_demonstrado"])
        self.assertTrue(any("ressalva" in e for e in ref["evidencia"]))
        deriva = next(r for r in leitura["relacoes"] if r["tipo"] == "deriva_de")
        self.assertNotEqual(deriva["relacao_nivel"], "confirmada")   # o estado não é afirmado

    def test_leitura_com_estado_demonstrado(self):
        reg, _ = self.planear()
        leitura = reg.get(self.uid_em(reg, "fichas/leituras-brutas/LEITURA_fonte-a.md"))
        ref = next(r for r in leitura["relacoes"] if r["tipo"] == "referencia_textual_atual")
        self.assertTrue(ref["estado_igual_demonstrado"])

    def test_varios_candidatos_pedem_intervencao(self):
        self.c.escrever("textos-limpos/autores/fonte-b-limpo.md", texto_fonte("b2", comum="outra"))
        self.c.escrever("textos roidos/fonte-b.md", texto_fonte("b-antigo"))
        self.c.indexar("textos roidos/fonte-b.md")
        (self.c.raiz / "textos roidos/fonte-b.md").unlink()
        _, rel = self.planear()
        amb = [s for s in rel["sinalizacoes"] if s["tipo"] == "referencia_atual_ambigua"]
        self.assertEqual(amb[0]["candidatos"], ["textos-limpos/autores/fonte-b-limpo.md", "textos-limpos/fonte-b.md"])

    def test_referencia_so_no_jsonl_e_associada_sem_inventar_estado(self):
        self.c.jsonl("textos limpos/fonte-b-limpo.md", 2, 700)     # sem linha SQLite nem ficheiro
        reg, rel = self.planear()
        self.assertEqual(rel["referencias_jsonl_registadas"], 1)
        hist = next(d for d in reg if d["localizacao"]["caminho"] == "textos limpos/fonte-b-limpo.md")
        self.assertEqual(hist["estados"], [])
        r = next(r for r in hist["relacoes"] if r["tipo"] == "referencia_textual_atual")
        self.assertEqual((r["alvo"], r["estado_igual_demonstrado"]),
                         (self.uid_em(reg, "textos-limpos/fonte-b.md"), False))
        self.aplicar()
        res = self.buscar("x", vetor_consulta=vetor(701), limite=1)["semantico"][0]
        self.assertEqual(res["caminho_referencia_atual"], "textos-limpos/fonte-b.md")

    def test_semantica_liga_leitura_historica_ao_documento_atual(self):
        self.c.escrever("textos roidos/fonte-b-limpo.md", texto_fonte("b-antigo", comum="estigmergia"))
        self.c.indexar("textos roidos/fonte-b-limpo.md")
        self.c.jsonl("textos roidos/fonte-b-limpo.md", 2, 500)
        (self.c.raiz / "textos roidos/fonte-b-limpo.md").unlink()
        self.migrar()
        res = self.buscar("x", vetor_consulta=vetor(501), limite=1)["semantico"][0]
        self.assertEqual(res["caminho_referencia_atual"], "textos-limpos/fonte-b.md")
        self.assertTrue(any("estado textual" in a for a in res["avisos"]))


if __name__ == "__main__":
    unittest.main()
