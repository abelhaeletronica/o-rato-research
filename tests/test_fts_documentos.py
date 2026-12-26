import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
import fts_documentos as fts
from documentos_rato import extrair_frontmatter, hash_corpo_indexado


class TestFTSDocumentos(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name)
        self.db = self.raiz / "teste.sqlite"
        pasta = self.raiz / "textos-limpos"
        pasta.mkdir()
        self.fonte = pasta / "fonte.md"
        self.fonte.write_text("---\ntitulo: Zircónio\n---\n\nArgila e barro.\n", encoding="utf-8")
        _, corpo = extrair_frontmatter(self.fonte.read_text(encoding="utf-8"))
        self.hash = hash_corpo_indexado(corpo)
        with sqlite3.connect(self.db) as c:
            c.executescript("""
                CREATE TABLE obras(id INTEGER PRIMARY KEY,rato_id TEXT);
                CREATE TABLE documentos(id INTEGER PRIMARY KEY,caminho TEXT,hash TEXT,
                    obra_id INTEGER,identidade_status TEXT);
                CREATE TABLE p6_linhas(documento_id INTEGER,doc_uid TEXT,papel_linha TEXT);
                CREATE TABLE p6_documentos(doc_uid TEXT,rato_id TEXT,natureza TEXT,
                    localizacao_estado TEXT,experimental INTEGER,habitual INTEGER,
                    caminho_atual TEXT,aprovado_sha256 TEXT);
                INSERT INTO obras VALUES(1,'obra');
                INSERT INTO p6_linhas VALUES(1,'uid','atual');
            """)
            c.execute("INSERT INTO documentos VALUES(1,'textos-limpos/fonte.md',?,1,'confirmada')",
                      (self.hash,))
            c.execute("""INSERT INTO p6_documentos VALUES
                ('uid','obra','markdown_fonte','presente',0,1,'textos-limpos/fonte.md',?)""",
                      (self.hash,))

    def test_sincronizacao_condicional_respeita_indice_inativo_e_base(self):
        self.assertIsNone(fts.sincronizar_se_ativo(self.db, self.raiz))
        with sqlite3.connect(self.db) as conn:
            self.assertFalse(fts.existe(conn))
        fts.sincronizar(self.db, self.raiz)
        resultado = fts.sincronizar_se_ativo(self.db, self.raiz)
        self.assertEqual(resultado["atualizados"], 0)
        with sqlite3.connect(self.db) as conn:
            self.assertTrue(fts.existe(conn))
            self.assertFalse(fts.v2.ativo(conn))

    def test_sincronizacao_e_invalidacao(self):
        self.assertEqual(fts.sincronizar(self.db, self.raiz)["atualizados"], 1)
        self.assertEqual(fts.sincronizar(self.db, self.raiz)["atualizados"], 0)
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute(
                "SELECT count(*) FROM documentos_fts_integral WHERE documentos_fts_integral MATCH 'argila'"
            ).fetchone()[0], 1)
            self.assertEqual(c.execute(
                "SELECT count(*) FROM documentos_fts_integral WHERE documentos_fts_integral MATCH 'zircónio'"
            ).fetchone()[0], 0)
            c.execute("UPDATE documentos SET hash='alterado' WHERE id=1")
            self.assertEqual(c.execute("SELECT count(*) FROM documentos_fts_integral").fetchone()[0], 0)
        self.assertEqual(fts.sincronizar(self.db, self.raiz)["pendentes"], 1)
        self.assertEqual(fts.diagnosticar(self.db, self.raiz)["indexados"], 0)

    def test_sem_aprovacao_fica_fora(self):
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE p6_documentos SET aprovado_sha256=NULL")
        self.assertEqual(fts.sincronizar(self.db, self.raiz)["indexados"], 0)


if __name__ == "__main__":
    unittest.main()
