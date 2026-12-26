"""Segmentação documental e produção de embeddings sob seleção explícita.

Diagnóstico e simulação não chamam modelos. A validação operacional BGE-M3
ocorreu nas etapas 6C/6D; nenhuma equivalência absoluta de artefatos é presumida.
"""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
from typing import Callable

from banco_rato import abrir_indice_leitura
from config_rato import EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO, ficheiro_regular, fonte_para_indexacao
from documentos_rato import hash_corpo_indexado, extrair_frontmatter, anexar_jsonl, bloquear_arquivo, gravar_texto
from embeddings_store import validar_vetor, bloquear_jsonl
from natureza_documental import natureza_resultado
from segmentacao_vetorial import CONFIGURACOES, carregar_tokenizador, segmentar, ARTEFATO_SHA256


EXPERIMENTO = Path(__file__).resolve().parents[2] / "experimentos/arrumar-vetorial"
ARMAZENAMENTO_PADRAO = EXPERIMENTO / "embeddings-documentais"
EQUIVALENCIA_OLLAMA_COMPROVADA = True
MODELO = "bge-m3"
DIMENSOES = 1024


def fonte_aprovada(raiz: Path, caminho: Path) -> Path:
    rel = caminho.resolve().relative_to(raiz.resolve()) if caminho.is_absolute() else caminho
    if not fonte_para_indexacao(rel) or not ficheiro_regular(raiz, rel):
        raise ValueError(f"Fonte original aprovada e direta exigida: {rel}")
    return rel


def fonte_atual(conn, rel):
    row = conn.execute("""SELECT d.obra_id, p.rato_id, p.doc_uid, d.hash,
        d.id AS documento_id, d.papel, d.deriva_de_documento_id, p.natureza
        FROM documentos d JOIN p6_linhas l ON l.documento_id=d.id AND l.papel_linha='atual'
        JOIN p6_documentos p ON p.doc_uid=l.doc_uid
        WHERE d.caminho=? AND p.caminho_atual=d.caminho AND p.natureza='markdown_fonte'
        AND p.localizacao_estado='presente' AND p.aprovado_sha256=d.hash AND p.estado_sha256=d.hash
        AND p.experimental=0 AND p.habitual=1""", (str(rel),)).fetchone()
    if not row:
        raise ValueError(f"Original sem aprovação atual no índice. Execute o Arrumar para {rel}.")
    return dict(row)


def _preparar_documental(raiz, db, caminho, gerar_segmentos):
    raiz = raiz.resolve()
    rel = fonte_aprovada(raiz, caminho)
    with closing(abrir_indice_leitura(db)) as conn:
        identidade = fonte_atual(conn, rel)
    bruto = (raiz / rel).read_bytes()
    texto = bruto.decode("utf-8")
    _, corpo = extrair_frontmatter(texto, strip_corpo=False)
    # O índice textual normaliza as quebras de linha. Os offsets usam o texto intacto.
    normalizado = corpo.replace("\r\n", "\n").replace("\r", "\n").strip()
    if hash_corpo_indexado(normalizado) != identidade["hash"]:
        raise ValueError(f"Original alterado desde a aprovação. Atualize o Arrumar para {rel}.")
    inicio_corpo = len(texto) - len(corpo)
    inicio_corpo_utf8 = len(texto[:inicio_corpo].encode("utf-8"))
    fonte_sha = hashlib.sha256(bruto).hexdigest()
    segmentos = gerar_segmentos(corpo, doc_uid=identidade["doc_uid"], fonte_sha256=fonte_sha,
                                 caminho=str(rel))
    corpo_sha = hashlib.sha256(corpo.encode()).hexdigest()
    for s in segmentos:
        s["inicio_fonte"] = inicio_corpo + s["inicio"]
        s["fim_fonte"] = inicio_corpo + s["fim"]
        s["inicio_fonte_utf8"] = inicio_corpo_utf8 + s["inicio_utf8"]
        s["fim_fonte_utf8"] = inicio_corpo_utf8 + s["fim_utf8"]
        if texto[s["inicio_fonte"]:s["fim_fonte"]] != s["texto"]:
            raise ValueError("Offset na fonte divergente")
        s.update({
            "categoria_embedding": "documental", "provedor_embedding": "ollama",
            "modelo_embedding": MODELO, "natureza_documental": identidade["natureza"],
            "natureza_trecho": natureza_resultado(
                {"papel": "fonte_textual", "tipo": "referencia", "texto": s["texto"]}, texto),
            "papel_sqlite": identidade["papel"], "documento_id": identidade["documento_id"],
            "obra_id": identidade["obra_id"], "rato_id": identidade["rato_id"],
            "deriva_de_documento_id": identidade["deriva_de_documento_id"],
            "corpo_sha256": corpo_sha,
        })
    return {"caminho": str(rel), "doc_uid": identidade["doc_uid"],
            "fonte_sha256": fonte_sha, "corpo_caracteres": len(corpo),
            "tokenizador_sha256": ARTEFATO_SHA256, "segmentos": segmentos}


def preparar(raiz: Path, db: Path, caminho: Path, *, limite: int, tokenizador=None,
            sobreposicao: int | None = None) -> dict:
    def gerar(corpo, **origem):
        return segmentar(corpo, limite=limite, tokenizer=tokenizador or carregar_tokenizador(),
                         sobreposicao=sobreposicao, **origem)
    plano = _preparar_documental(raiz, db, caminho, gerar)
    return dict(plano, limite=limite,
                sobreposicao_alvo=CONFIGURACOES[limite] if sobreposicao is None else sobreposicao)


def planejar_flexivel(raiz, db, caminho, tokenizador=None):
    from functools import partial
    from segmentacao_vetorial import LIMITE_FLEXIVEL, POLITICA_FLEXIVEL, segmentar_flexivel
    plano = _preparar_documental(raiz, db, caminho, partial(segmentar_flexivel, tokenizer=tokenizador or carregar_tokenizador()))
    return dict(plano, limite=LIMITE_FLEXIVEL, sobreposicao_alvo=0, politica=POLITICA_FLEXIVEL)


def destino(plano: dict, armazenamento: Path = ARMAZENAMENTO_PADRAO) -> Path:
    if "politica" in plano:
        from segmentacao_vetorial import POLITICA_FLEXIVEL, LIMITE_FLEXIVEL
        if (plano["politica"] != POLITICA_FLEXIVEL or plano["limite"] != LIMITE_FLEXIVEL
                or plano["sobreposicao_alvo"] != 0):
            raise ValueError("Política documental flexível inválida.")
        return armazenamento / f"{plano['doc_uid']}-flexivel-v1.jsonl"
    sufixo = (f"-{plano['sobreposicao_alvo']}"
              if plano['sobreposicao_alvo'] != CONFIGURACOES[plano['limite']] else "")
    return armazenamento / f"{plano['doc_uid']}-{plano['limite']}{sufixo}.jsonl"


def diagnosticar(plano: dict, armazenamento: Path = ARMAZENAMENTO_PADRAO) -> dict:
    estado, _ = _validar_plano(plano, destino(plano, armazenamento))
    return estado


def _validar_plano(plano, arquivo):
    """Diagnóstico e consumo compartilham os mesmos registros validados."""
    existentes = {}
    if arquivo.is_file():
        for numero, linha in enumerate(arquivo.read_text(encoding="utf-8").splitlines(), 1):
            try:
                reg = json.loads(linha)
            except json.JSONDecodeError as exc:
                raise ValueError(f"JSONL inválido na linha {numero}: {exc}") from exc
            uid = reg.get("segmento_id")
            if uid in existentes:
                raise ValueError(f"Segmento duplicado no JSONL: {uid}")
            existentes[uid] = reg
    presentes = 0
    for seg in plano["segmentos"]:
        reg = existentes.get(seg["segmento_id"])
        if reg is None:
            continue
        if any(reg.get(k) != seg[k] for k in (
                "texto", "texto_sha256", "fonte_sha256", "doc_uid", "politica",
                "inicio_fonte_utf8", "fim_fonte_utf8", "limite_tokens", "sobreposicao_alvo",
                "categoria_embedding", "modelo_embedding", "provedor_embedding")):
            raise ValueError(f"Registro existente divergente: {seg['segmento_id']}")
        validar_vetor(reg.get("embedding"), DIMENSOES)
        presentes += 1
    return {"destino": str(arquivo), "segmentos": len(plano["segmentos"]),
            "presentes": presentes, "pendentes": len(plano["segmentos"]) - presentes,
            "registros_obsoletos": len(existentes) - presentes}, existentes


def carregar_documental(raiz, banco, caminho, corpo_sha):
    raiz, caminho = raiz.resolve(), caminho.resolve()
    with closing(abrir_indice_leitura(banco)) as conn:
        fonte = fonte_atual(conn, caminho.resolve().relative_to(raiz))
    if fonte["hash"] != corpo_sha:
        raise ValueError("Original alterado. Atualize o Arrumar antes da síntese.")
    pasta = raiz / EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO
    flexivel = pasta / f"{fonte['doc_uid']}-flexivel-v1.jsonl"
    plano = (planejar_flexivel(raiz, banco, caminho) if flexivel.exists() or flexivel.is_symlink()
             else preparar(raiz, banco, caminho, limite=512))
    arquivo = destino(plano, pasta)
    if plano["doc_uid"] != fonte["doc_uid"] or not arquivo.is_file() or arquivo.is_symlink():
        raise ValueError("Índice BGE-M3 ausente para este original. Execute o Arrumar.")
    with bloquear_jsonl(arquivo):
        estado, registros = _validar_plano(plano, arquivo)
        if not registros or estado["pendentes"] or estado["registros_obsoletos"]:
            raise ValueError("Índice BGE-M3 incompleto ou antigo. Atualize o Arrumar.")
        vetores = {r["segmento_id"]: r["embedding"]
                   for r in registros.values()}
    bruto = caminho.read_bytes()
    if hashlib.sha256(bruto).hexdigest() != plano["fonte_sha256"]:
        raise ValueError("O original mudou durante a seleção interna.")
    return plano, vetores, bruto.decode()


def _registros_documentais(arquivo: Path, doc_uid: str) -> list[dict]:
    """Aceita somente o JSONL documental integral de uma identidade P6."""
    if arquivo.is_symlink() or not arquivo.is_file():
        raise ValueError(f"JSONL documental ausente ou não regular: {arquivo}")
    registros = [json.loads(linha) for linha in arquivo.read_text(encoding="utf-8").splitlines()
                 if linha.strip()]
    if not registros or any(r.get("categoria_embedding") != "documental" or
                            r.get("doc_uid") != doc_uid for r in registros):
        raise ValueError(f"JSONL misto ou com identidade divergente: {arquivo}")
    for r in registros:
        vetor = r.get("embedding")
        validar_vetor(vetor, len(vetor) if isinstance(vetor, list) else 0)
    return registros


def podar_documental(arquivo: Path, doc_uid: str, *, fonte_sha256: str | None = None,
                    novo_caminho: str | None = None) -> str:
    """Poda representação regenerável ou atualiza apenas o caminho de uma renomeação.

    Não toca JSONL interpretativos, embeddings adicionais nem outros modelos.
    O chamador comprova autorização e identidade P6 antes desta operação.
    """
    with bloquear_arquivo(arquivo.with_suffix(".process.lock"), nao_bloqueante=True):
        pendente = arquivo.with_suffix(".pendente")
        if not arquivo.exists():
            if novo_caminho is None:
                pendente.unlink(missing_ok=True)
            return "ausente"
        registros = _registros_documentais(arquivo, doc_uid)
        if novo_caminho is not None:
            if not fonte_sha256 or any(r.get("fonte_sha256") != fonte_sha256 for r in registros):
                raise ValueError("Renomeação sem correspondência material comprovada")
            if all(r.get("caminho") == novo_caminho for r in registros):
                return "inalterado"
            for r in registros:
                r["caminho"] = novo_caminho
            gravar_texto(arquivo, "".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n"
                                         for r in registros))
            pendente.unlink(missing_ok=True)
            return "renomeado"
        arquivo.unlink()
        pendente.unlink(missing_ok=True)
        return "podado"


def substituir_documental(plano: dict, raiz: Path, gerar: Callable[[str], list[float]],
                          *, armazenamento: Path, bloqueio_promocao=None) -> dict:
    """Gera em arquivo de retomada e promove atomicamente uma versão completa.

    O JSONL anterior continua legível até a promoção; leitores devem validar o
    hash da fonte, como já fazem os caminhos de recuperação documental.
    """
    arquivo = destino(plano, armazenamento)
    # O Farejar só descobre *.jsonl; um checkpoint incompleto nunca entra na busca.
    pendente = arquivo.with_suffix(".pendente")
    with bloquear_arquivo(arquivo.with_suffix(".process.lock"), nao_bloqueante=True):
        atuais = _registros_documentais(arquivo, plano["doc_uid"]) if arquivo.exists() else []
        if atuais and any((r.get("provedor_embedding"), r.get("modelo_embedding")) !=
                          ("ollama", MODELO) for r in atuais):
            raise ValueError("JSONL documental pertence a outro espaço vetorial; preservado")
        for r in atuais:
            validar_vetor(r["embedding"], DIMENSOES)
        if atuais and len(atuais) == len(plano["segmentos"]) and all(
            r.get("segmento_id") == s["segmento_id"] and r.get("texto_sha256") == s["texto_sha256"]
            and r.get("fonte_sha256") == plano["fonte_sha256"]
            for r, s in zip(atuais, plano["segmentos"], strict=True)):
            if any(r.get("caminho") != plano["caminho"] for r in atuais):
                for r in atuais:
                    r["caminho"] = plano["caminho"]
                gravar_texto(arquivo, "".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n"
                                             for r in atuais))
                return {"estado": "renomeado", "produzidos": 0}
            return {"estado": "inalterado", "produzidos": 0}
        if pendente.exists():
            anteriores = _registros_documentais(pendente, plano["doc_uid"])
            if any((r.get("provedor_embedding"), r.get("modelo_embedding")) !=
                   ("ollama", MODELO) for r in anteriores):
                raise ValueError("Checkpoint pertence a outro espaço vetorial")
            for r in anteriores:
                validar_vetor(r["embedding"], DIMENSOES)
            if (len(anteriores) > len(plano["segmentos"]) or any(
                r.get("segmento_id") != s["segmento_id"] or
                r.get("fonte_sha256") != plano["fonte_sha256"]
                for r, s in zip(anteriores, plano["segmentos"]))):
                pendente.unlink()
                anteriores = []
        else:
            anteriores = []
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        produzidos = 0
        for seg in plano["segmentos"][len(anteriores):]:
            vetor = gerar(seg["texto"])
            validar_vetor(vetor, DIMENSOES)
            if hashlib.sha256((raiz / plano["caminho"]).read_bytes()).hexdigest() != plano["fonte_sha256"]:
                raise RuntimeError("Fonte alterada durante a vetorização")
            anexar_jsonl(pendente, dict(seg, embedding=vetor))
            produzidos += 1
        if hashlib.sha256((raiz / plano["caminho"]).read_bytes()).hexdigest() != plano["fonte_sha256"]:
            raise RuntimeError("Fonte alterada antes da promoção vetorial")
        completos = _registros_documentais(pendente, plano["doc_uid"])
        if len(completos) != len(plano["segmentos"]):
            raise RuntimeError("JSONL documental incompleto")
        from contextlib import nullcontext
        with bloqueio_promocao() if bloqueio_promocao else nullcontext():
            if hashlib.sha256((raiz / plano["caminho"]).read_bytes()).hexdigest() != plano["fonte_sha256"]:
                raise RuntimeError("Fonte alterada durante a promoção vetorial")
            os.replace(pendente, arquivo)
        return {"estado": "substituido", "produzidos": produzidos}


def vetorizar_simulado(plano: dict, raiz: Path, embedding_fn: Callable[[str], list[float]],
                       *, armazenamento: Path = ARMAZENAMENTO_PADRAO) -> dict:
    """Núcleo testável com transporte injetado; a CLI não o habilita para modelos reais."""
    arquivo = destino(plano, armazenamento)
    with bloquear_arquivo(arquivo.with_suffix(".process.lock")):
        estado = diagnosticar(plano, armazenamento)
        presentes = set()
        if arquivo.is_file():
            for linha in arquivo.read_text(encoding="utf-8").splitlines():
                presentes.add(json.loads(linha)["segmento_id"])
        for seg in plano["segmentos"]:
            if seg["segmento_id"] in presentes:
                continue
            vetor = embedding_fn(seg["texto"])
            validar_vetor(vetor, DIMENSOES)
            fonte = raiz / plano["caminho"]
            if hashlib.sha256(fonte.read_bytes()).hexdigest() != plano["fonte_sha256"]:
                raise RuntimeError("Fonte alterada durante a vetorização; operação interrompida")
            arquivo.parent.mkdir(parents=True, exist_ok=True)
            anexar_jsonl(arquivo, dict(seg, embedding=vetor))
            presentes.add(seg["segmento_id"])
        return diagnosticar(plano, armazenamento)


def embeddings_indexacao(textos: list[str], modelo: str, *, post_fn=None) -> list[list[float]]:
    """Exige entradas integrais em cada sublote, sem recorrer ao endpoint legado."""
    from inferencia_rato import ollama_embeddings_lote

    return ollama_embeddings_lote(textos, modelo, tentativas=1, truncar=False,
                                  permitir_legado=False, post_fn=post_fn)


def embedding_documental(texto: str, *, post_fn=None) -> list[float]:
    return embeddings_indexacao([texto], MODELO, post_fn=post_fn)[0]


def vetorizar_local(plano: dict, raiz: Path, *, armazenamento: Path = ARMAZENAMENTO_PADRAO,
                    autorizar_real: bool = False, post_fn=None) -> dict:
    """Adaptador Ollama sob seleção explícita, sempre com truncate=false.

    `post_fn` permite testar o contrato de transporte sem chamadas de modelo.
    """
    if not autorizar_real:
        raise RuntimeError("Primeira vetorização real requer aprovação posterior")
    if not EQUIVALENCIA_OLLAMA_COMPROVADA:
        raise RuntimeError("Equivalência do tokenizador Ollama ainda não demonstrada")

    def obter(texto: str) -> list[float]:
        return embedding_documental(texto, post_fn=post_fn)

    substituir_documental(plano, raiz, obter, armazenamento=armazenamento)
    return diagnosticar(plano, armazenamento)
