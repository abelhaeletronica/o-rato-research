"""Additive JSONL storage. No search, chunking, or provider calls here."""

from contextlib import contextmanager
import hashlib
import json
import math
import os
import tempfile
import unicodedata
from pathlib import Path

from documentos_rato import bloquear_arquivo


def identidade(registro):
    if not isinstance(registro, dict):
        raise ValueError("Registro JSONL deve ser um objeto")
    texto = registro.get("texto")
    caminho = registro.get("caminho") or registro.get("arquivo")
    if not isinstance(texto, str) or not texto.strip() or not caminho:
        raise ValueError("Registro sem texto ou referencia documental")
    if not registro.get("tipo") or type(registro.get("parte")) is not int:
        raise ValueError("Registro sem tipo/parte confiavel")
    sha = hashlib.sha256(texto.encode("utf-8")).hexdigest()
    chave = [os.path.normpath(str(caminho)), registro["tipo"], registro["parte"], sha]
    cid = hashlib.sha256(json.dumps(chave, ensure_ascii=False).encode()).hexdigest()
    if registro.get("texto_sha256", sha) != sha or registro.get("chunk_id", cid) != cid:
        raise ValueError("Identidade textual divergente")
    return cid, sha


def validar_vetor(vetor, dimensoes):
    if not isinstance(vetor, list) or len(vetor) != dimensoes or not vetor:
        raise ValueError("Dimensoes de embedding invalidas")
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in vetor):
        raise ValueError("Embedding nao numerico ou nao finito")
    norma = math.hypot(*vetor)
    if not math.isfinite(norma) or norma == 0:
        raise ValueError("Norma de embedding invalida")


def validar_chunk_sqlite_migrado(conn, raiz, registro, hashes_fonte=None):
    """Confere um JSONL novo com o chunk textual e a identidade P6 atuais.

    A origem SQLite é apenas uma âncora de proveniência; o vetor deixa de
    depender de ``chunks.embedding_json`` após a migração.
    """
    from config_rato import ficheiro_regular, pertence_ao_corpus
    from documentos_rato import hash_corpo_indexado, ler_documento_indexado

    if registro.get("origem_registro") != "chunk_sqlite_migrado" or registro.get("tipo") != "chunk-textual":
        raise ValueError("Contrato de chunk migrado inválido")
    caminho = registro.get("caminho")
    if not isinstance(caminho, str) or not pertence_ao_corpus(caminho) or not ficheiro_regular(raiz, caminho):
        raise ValueError("Fonte do chunk migrado fora do corpus autorizado")
    row = conn.execute(
        "SELECT d.caminho,d.hash,c.parte,c.texto,c.hash,p.doc_uid,p.natureza,"
        "p.localizacao_estado,p.caminho_atual FROM chunks c "
        "JOIN documentos d ON d.id=c.documento_id "
        "JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual' "
        "JOIN p6_documentos p ON p.doc_uid=l.doc_uid WHERE c.id=? AND d.id=?",
        (registro.get("origem_chunk_sqlite"), registro.get("documento_id")),
    ).fetchone()
    if row is None:
        raise ValueError("Chunk ou identidade P6 ausente")
    doc_path, body_sha, parte, texto, chunk_sha, uid, natureza, localizacao, atual = row
    if (doc_path != caminho or body_sha != registro.get("corpo_sha256")
            or parte != registro.get("parte") or texto != registro.get("texto")
            or chunk_sha != registro.get("texto_sha256") or uid != registro.get("doc_uid")
            or natureza != registro.get("natureza_documental")
            or unicodedata.normalize("NFC", atual or "") != unicodedata.normalize("NFC", caminho)
            or chunk_sha != hashlib.sha256(texto.encode()).hexdigest()
            or registro.get("categoria_embedding") !=
            ("documental" if natureza == "markdown_fonte" else "interpretativo")):
        raise ValueError("Texto, natureza ou proveniência do chunk migrado diverge")
    identidade(registro)
    modelo = (registro.get("provedor_embedding"), registro.get("modelo_embedding"))
    dimensoes = {("openai", "text-embedding-3-small"): 1536, ("ollama", "bge-m3"): 1024}.get(modelo)
    if dimensoes is None:
        raise ValueError("Modelo do chunk migrado diverge")
    validar_vetor(registro.get("embedding"), dimensoes)
    hashes_fonte = {} if hashes_fonte is None else hashes_fonte
    if caminho not in hashes_fonte:
        fonte = raiz / caminho
        hashes_fonte[caminho] = (hashlib.sha256(fonte.read_bytes()).hexdigest(),
                                hash_corpo_indexado(ler_documento_indexado(fonte).corpo))
    if hashes_fonte[caminho] != (registro.get("fonte_sha256"), body_sha):
        raise ValueError("Estado material da fonte mudou")
    return localizacao == "presente"


def possui(registro, provedor, modelo, dimensoes):
    _, sha = identidade(registro)
    origem = registro.get("provedor_embedding")
    # Only the historically explicit BGE model has this legacy convention.
    if origem is None and registro.get("modelo_embedding") == "bge-m3":
        origem = "ollama"
    if origem == provedor and registro.get("modelo_embedding") == modelo:
        validar_vetor(registro.get("embedding"), dimensoes)
        return True
    extras = registro.get("embeddings_adicionais", {})
    if not isinstance(extras, dict):
        raise ValueError("Embeddings adicionais invalidos")
    chave = f"{provedor}:{modelo}:{dimensoes}"
    if chave not in extras:
        return False
    extra = extras[chave]
    if not isinstance(extra, dict) or any(extra.get(k) != v for k, v in {
        "provedor": provedor, "modelo": modelo, "dimensoes": dimensoes,
        "texto_sha256": sha,
    }.items()):
        raise ValueError("Proveniencia do embedding divergente")
    validar_vetor(extra.get("vetor"), dimensoes)
    return True


@contextmanager
def bloquear_jsonl(arquivo):
    """Serializa publicações no mesmo inode auxiliar, inclusive após replace."""
    if arquivo.is_symlink() or arquivo.name.startswith("._"):
        raise ValueError("Selecione um JSONL regular, nao um alias/AppleDouble")
    with bloquear_arquivo(Path(str(arquivo) + ".backfill.lock"), nao_bloqueante=True):
        yield


def backfill(arquivo, provedor, modelo, dimensoes, gerar, limite=5, lote=5, dry_run=False):
    """Resume per batch; preserve legacy JSON bytes and never regenerate readings."""
    arquivo = Path(arquivo)
    if limite <= 0 or lote <= 0 or dimensoes <= 0:
        raise ValueError("Limite, lote e dimensoes devem ser positivos")
    with bloquear_jsonl(arquivo):
        original = arquivo.read_bytes()
        linhas = original.splitlines(keepends=True)
        registros = [json.loads(linha) if linha.strip() else None for linha in linhas]
        pendentes = []
        ids = set()
        for i, registro in enumerate(registros):
            if registro is None:
                continue
            cid, _ = identidade(registro)
            if cid in ids:
                raise ValueError("chunk_id duplicado no arquivo")
            ids.add(cid)
            if not possui(registro, provedor, modelo, dimensoes):
                pendentes.append(i)
        selecionados = pendentes[:limite]
        resumo = {"pendentes": len(pendentes), "selecionados": len(selecionados), "gravados": 0}
        if dry_run:
            return resumo
        for inicio in range(0, len(selecionados), lote):
            indices = selecionados[inicio:inicio + lote]
            vetores = gerar([registros[i]["texto"] for i in indices], provedor, modelo)
            if not isinstance(vetores, list) or len(vetores) != len(indices):
                raise ValueError("Quantidade de embeddings divergente")
            for vetor in vetores:
                validar_vetor(vetor, dimensoes)
            for i, vetor in zip(indices, vetores):
                registro = registros[i]
                cid, sha = identidade(registro)
                extra = {"provedor": provedor, "modelo": modelo, "dimensoes": dimensoes,
                         "texto_sha256": sha, "vetor": vetor}
                campos = {"chunk_id": cid, "texto_sha256": sha,
                          "embeddings_adicionais": {**registro.get("embeddings_adicionais", {}),
                                                    f"{provedor}:{modelo}:{dimensoes}": extra}}
                if "embeddings_adicionais" not in registro and "chunk_id" not in registro and "texto_sha256" not in registro:
                    # Append fields without reserializing even one old float token.
                    corpo = linhas[i].rstrip()
                    linhas[i] = corpo[:-1] + b", " + json.dumps(campos, ensure_ascii=False, allow_nan=False).encode()[1:] + b"\n"
                else:
                    registro.update(campos)
                    linhas[i] = (json.dumps(registro, ensure_ascii=False, allow_nan=False) + "\n").encode()
            if arquivo.read_bytes() != original:
                raise RuntimeError("JSONL alterado durante backfill; lote nao publicado")
            backup = Path(str(arquivo) + ".backfill.bak")
            if not backup.exists():
                with backup.open("xb") as f:
                    f.write(original)
                    f.flush()
                    os.fsync(f.fileno())
            fd, nome = tempfile.mkstemp(prefix=arquivo.name + ".", suffix=".tmp", dir=arquivo.parent)
            try:
                with os.fdopen(fd, "wb") as f:
                    os.fchmod(f.fileno(), arquivo.stat().st_mode & 0o777)
                    f.write(b"".join(linhas))
                    f.flush()
                    os.fsync(f.fileno())
                if arquivo.read_bytes() != original:
                    raise RuntimeError("JSONL alterado antes da publicacao")
                os.replace(nome, arquivo)
                original = b"".join(linhas)
            finally:
                if os.path.exists(nome):
                    os.unlink(nome)
            resumo["gravados"] += len(indices)
        return resumo


LIMITE_LEITURA_EMBEDDING_CARACTERES = 5000  # contrato histórico do Roer


def preparar_texto_leitura_embedding(texto: str, limite: int = LIMITE_LEITURA_EMBEDDING_CARACTERES) -> str:
    """Projeção interpretativa histórica, com truncamento declarado no registro."""
    texto = texto.strip()
    if len(texto) <= limite:
        return texto
    inicio = int(limite * 0.7)
    fim = limite - inicio
    return texto[:inicio].rstrip() + "\n[...]\n" + texto[-fim:].lstrip()
