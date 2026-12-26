"""SQL do índice integral. A versão 2 estende o esquema base."""

DDL_BASE = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS documentos_fts_integral USING fts5(texto)",
    """CREATE TABLE IF NOT EXISTS documentos_fts_proveniencia (
        documento_id INTEGER PRIMARY KEY REFERENCES documentos(id) ON DELETE CASCADE,
        doc_uid TEXT NOT NULL UNIQUE,
        rato_id TEXT,
        caminho TEXT NOT NULL,
        corpo_sha256 TEXT NOT NULL,
        ficheiro_sha256 TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_limpar
       AFTER DELETE ON documentos_fts_proveniencia BEGIN
         DELETE FROM documentos_fts_integral WHERE rowid=old.documento_id;
       END""",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_invalidar
       AFTER UPDATE OF hash,caminho,obra_id,identidade_status ON documentos
       WHEN old.hash IS NOT new.hash OR old.caminho IS NOT new.caminho
         OR old.obra_id IS NOT new.obra_id OR old.identidade_status IS NOT new.identidade_status
       BEGIN DELETE FROM documentos_fts_proveniencia WHERE documento_id=old.id; END""",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_remover
       AFTER DELETE ON documentos BEGIN
         DELETE FROM documentos_fts_proveniencia WHERE documento_id=old.id;
       END""",
)


DDL_V2 = (
    "CREATE TABLE IF NOT EXISTS documentos_fts_versao (versao INTEGER PRIMARY KEY CHECK(versao=2))",
    """CREATE TABLE IF NOT EXISTS documentos_fts_meta (
        documento_id INTEGER PRIMARY KEY, natureza TEXT NOT NULL, aprovado INTEGER NOT NULL,
        experimental INTEGER NOT NULL, habitual INTEGER NOT NULL, tokens INTEGER NOT NULL)""",
    "CREATE VIRTUAL TABLE IF NOT EXISTS documentos_fts_vocab USING fts5vocab(documentos_fts_integral, instance)",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_meta_limpar AFTER DELETE ON documentos_fts_proveniencia
       BEGIN DELETE FROM documentos_fts_meta WHERE documento_id=old.documento_id; END""",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_p6_invalidar AFTER UPDATE ON p6_documentos
       WHEN old.natureza IS NOT new.natureza OR old.aprovado_sha256 IS NOT new.aprovado_sha256
         OR old.estado_sha256 IS NOT new.estado_sha256 OR old.caminho_atual IS NOT new.caminho_atual
         OR old.localizacao_estado IS NOT new.localizacao_estado OR old.experimental IS NOT new.experimental
         OR old.habitual IS NOT new.habitual OR old.rato_id IS NOT new.rato_id
       BEGIN DELETE FROM documentos_fts_proveniencia WHERE doc_uid=old.doc_uid; END""",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_p6_remover AFTER DELETE ON p6_documentos
       BEGIN DELETE FROM documentos_fts_proveniencia WHERE doc_uid=old.doc_uid; END""",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_linha_invalidar AFTER UPDATE ON p6_linhas
       BEGIN DELETE FROM documentos_fts_proveniencia WHERE documento_id=old.documento_id; END""",
    """CREATE TRIGGER IF NOT EXISTS documentos_fts_linha_remover AFTER DELETE ON p6_linhas
       BEGIN DELETE FROM documentos_fts_proveniencia WHERE documento_id=old.documento_id; END""",
)
