"""Verificação local da origem dos resultados. Cache limitado a uma única busca."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import defaultdict
from pathlib import Path

from config_rato import ficheiro_regular, memoria_do_percurso, pertence_ao_corpus
from documentos_rato import extrair_frontmatter, partes_leitura_bruta
from segmentacao_arrumar import quebrar_em_chunks


def sha(texto):
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _exigir(condicao, motivo):
    if not condicao:
        raise ValueError(motivo)


def _intervalo(bruto, trecho, palavras=None):
    """Só tolera diferenças de espaços e quebras. Nunca escolhe a primeira duplicata."""
    if palavras is None:
        palavras = list(re.finditer(r"\S+", bruto))
    alvo = trecho.split()
    _exigir(alvo, "Trecho vazio")
    candidatos = []
    for i, palavra in enumerate(palavras):
        if palavra[0] != alvo[0] or i + len(alvo) > len(palavras):
            continue
        if all(palavras[i+j][0] == token for j, token in enumerate(alvo)):
            candidatos.append((palavra.start(), palavras[i+len(alvo)-1].end()))
            _exigir(len(candidatos) == 1, "Passagem repetida na fonte")
    _exigir(candidatos, "Passagem ausente da fonte")
    return candidatos[0]


def _registros(raiz, fonte, corpo):
    from contratos_roer import render_leitura
    from registros_roer import serializar

    caminho = str((raiz / fonte).resolve())
    pasta = Path("fichas/geracoes-canonicas") / sha(caminho) / sha(corpo)
    indice = defaultdict(set)
    hash_corpo = sha(corpo)
    for arquivo in (raiz / pasta).glob("*.json"):
        if not ficheiro_regular(raiz, arquivo.relative_to(raiz)):
            continue
        reg = json.loads(arquivo.read_text(encoding="utf-8"))
        ident = reg["identidade"]
        if not ident["etapa"].startswith("leitura_"):
            continue
        resultado = reg["resultado"]
        numero = int(ident["etapa"].split("_")[1])
        _exigir(arquivo.stem == sha(serializar(ident))
                and reg["sha256"] == sha(serializar(resultado))
                and ident["fonte"]["sha256"] == hash_corpo
                and ident["fonte"]["caminho"] == caminho
                and ident["partes_fornecidas"] == [numero]
                and len(ident["entradas"]) == 1, "Registo canónico inconsistente")
        leitura = render_leitura(resultado["objeto"], numero).strip()
        indice[numero, sha(leitura)].add(ident["entradas"][0])
    return indice


class Verificador:
    def __init__(self, conn, raiz):
        self.conn = conn
        self.raiz = Path(raiz).resolve()
        self.documentos = {}
        self.registros = {}
        self.segmentos = {}
        self.partes = {}
        self.ultima_fonte = None

    def _documento(self, rel):
        if rel not in self.documentos:
            _exigir(pertence_ao_corpus(rel) and ficheiro_regular(self.raiz, rel),
                    "Documento ausente ou fora do corpus")
            bruto = (self.raiz / rel).read_bytes().decode("utf-8")
            meta, corpo = extrair_frontmatter(bruto)
            row = self.conn.execute(
                "SELECT d.id,d.hash,d.deriva_de_documento_id,p.doc_uid,p.caminho_atual,p.estado_sha256 "
                "FROM documentos d JOIN p6_linhas l ON l.documento_id=d.id "
                "JOIN p6_documentos p ON p.doc_uid=l.doc_uid "
                "WHERE d.caminho=? "
                "AND l.papel_linha='atual' AND p.localizacao_estado='presente'", (str(rel),)
            ).fetchall()
            nfc = lambda p: unicodedata.normalize("NFC", p or "")
            _exigir(len(row) == 1 and row[0][1] == sha(corpo)
                    and row[0][5] == row[0][1] and nfc(row[0][4]) == nfc(str(rel)),
                    "Identidade ou corpo divergente do índice")
            self.documentos[rel] = bruto, meta, corpo, tuple(row[0][:4])
        return self.documentos[rel]

    def _entrada(self, leitura, item):
        from embeddings_store import preparar_texto_leitura_embedding

        raw, meta, corpo_leitura, (lid, _, pai, uid) = self._documento(leitura)
        n = item["parte"]
        _exigir(type(n) is int and n > 0, "Número de parte inválido")
        _exigir(meta.get("fonte-sha256"), "Leitura antiga sem hash da fonte")
        _exigir(item.get("documento_id") in (None, lid) and item.get("doc_uid") in (None, uid)
                and meta.get("doc_uid") in (None, uid)
                and item.get("leitura_sha256") in (None, sha(raw)), "Identidade da leitura divergente")
        if leitura not in self.partes:
            self.partes[leitura] = partes_leitura_bruta(corpo_leitura)
        partes = self.partes[leitura]
        _exigir(len(partes) == meta.get("chunks-processados") and n <= len(partes),
                "Partes da leitura incompletas")
        texto = partes[n-1]
        _exigir(item["texto"] in (texto, preparar_texto_leitura_embedding(texto)),
                "O resultado não corresponde à parte da leitura")
        fonte = Path("textos-limpos") / meta["arquivo-original"]
        _exigir(fonte.parent == Path("textos-limpos"), "Caminho de origem inválido")
        bruto, _, corpo, (fid, _, _, fuid) = self._documento(fonte)
        _exigir(sha(bruto) == meta["fonte-sha256"]
                and meta.get("fonte-conteudo-sha256") in (None, sha(corpo))
                and item.get("fonte_sha256") in (None, sha(bruto))
                and meta.get("fonte-doc") in (None, fuid)
                and pai in (None, fid) and item.get("deriva_de_documento_id") in (None, fid),
                "Versão ou identidade da fonte divergente")
        if fonte not in self.registros:
            self.registros[fonte] = _registros(self.raiz, fonte, corpo)
        hashes = self.registros[fonte].get((n, sha(texto)), set())
        _exigir(len(hashes) == 1, "Entrada canónica ausente ou ambígua")
        esperado = next(iter(hashes))
        linha = self.conn.execute("SELECT texto FROM chunks WHERE documento_id=? AND parte=?",
                                  (fid, n)).fetchone()
        if linha and sha(linha[0]) == esperado:
            entrada, via = linha[0], "SQLite + hash canónico"
        else:
            if leitura not in self.segmentos:
                seg = meta["segmentacao"]
                self.segmentos[leitura] = quebrar_em_chunks(
                    corpo, max_palavras=seg["max_palavras"], sobreposicao=seg["sobreposicao"])
            segmentos = self.segmentos[leitura]
            _exigir(len(segmentos) == len(partes) and sha(segmentos[n-1]) == esperado,
                    "Segmentação divergente da entrada canónica")
            entrada, via = segmentos[n-1], "reconstrução + hash canónico"
        return fonte, entrada, via, pai == fid

    def verificar(self, item):
        try:
            return self._verificar(item)
        except (ValueError, KeyError, TypeError, IndexError, OSError, sqlite3.Error) as erro:
            return {"estado": "pista", "motivo": str(erro) or "Origem não confirmada"}

    def _verificar(self, item):
        rel = Path(item.get("caminho_leitura") or item["caminho"])
        vinculo = None
        if memoria_do_percurso(rel):
            return {"estado": "memória", "motivo": "Memória do percurso"}
        if item.get("referencia_tipo") == "integral_v2":
            bruto, _, corpo, (did, _, _, uid) = self._documento(rel)
            elegivel = self.conn.execute("""SELECT 1 FROM p6_linhas l JOIN p6_documentos p ON p.doc_uid=l.doc_uid
                JOIN documentos d ON d.id=l.documento_id WHERE d.id=? AND l.doc_uid=?
                AND l.papel_linha='atual' AND p.experimental=0 AND p.habitual=1
                AND (p.natureza!='markdown_fonte' OR p.aprovado_sha256=d.hash)""", (did, uid)).fetchone()
            _exigir(elegivel, "Documento deixou de ser elegível para evidência habitual")
            a, b = item["inicio_corpo"], item["fim_corpo"]
            _exigir(item["documento_id"] == did and item["doc_uid"] == uid
                    and item["ficheiro_sha256"] == sha(bruto)
                    and item["corpo_sha256"] == sha(corpo)
                    and 0 <= a < b <= len(corpo) and corpo[a:b] == item["texto"],
                    "Recorte integral ou identidade divergente")
            deslocamento = bruto.rfind(corpo)
            _exigir(deslocamento >= 0, "Corpo ausente do ficheiro")
            lo, hi = deslocamento+a, deslocamento+b
            return dict(estado="verificado", via="índice integral e ficheiro verificado",
                        caminho=str(rel), doc_uid=uid, fonte_sha256=sha(bruto),
                        entrada_sha256=sha(item["texto"]), trecho_sha256=sha(bruto[lo:hi]),
                        inicio=lo, fim=hi, linha=bruto.count("\n", 0, lo)+1,
                        texto=bruto[lo:hi], vinculo_sqlite=True)
        if rel.parent == Path("fichas/leituras-brutas"):
            _exigir(item.get("origem_busca") != "textual",
                    "O recorte FTS da leitura não identifica uma parte do Roer")
            fonte, entrada, via, vinculo = self._entrada(rel, item)
        else:
            _exigir(rel.parent == Path("textos-limpos") and
                    (item.get("origem_busca") in ("textual", "semantica_documental")
                     or item.get("categoria_embedding") == "documental"),
                    "Resultado derivado sem ligação verificável")
            fonte, entrada, via = rel, item["texto"], "trecho documental"
        bruto, _, _, (fid, _, _, uid) = self._documento(fonte)
        if vinculo is None:
            _exigir(item.get("documento_id") in (None, fid) and item.get("doc_uid") in (None, uid)
                    and item.get("fonte_sha256") in (None, sha(bruto)), "Fonte alterada")
        if item.get("origem_busca") == "semantica_documental" and vinculo is None:
            a, b = item["inicio_fonte_utf8"], item["fim_fonte_utf8"]
            raw = bruto.encode()
            _exigir(0 <= a < b <= len(raw) and raw[a:b] == entrada.encode(), "Intervalo divergente")
            lo = len(raw[:a].decode())
            hi = lo + len(entrada)
        else:
            if fonte != self.ultima_fonte:
                self.palavras = list(re.finditer(r"\S+", bruto))
                self.ultima_fonte = fonte
            lo, hi = _intervalo(bruto, entrada, self.palavras)
        literal = bruto[lo:hi]
        return dict(estado="verificado", via=via, caminho=str(fonte), doc_uid=uid,
                    fonte_sha256=sha(bruto), entrada_sha256=sha(entrada), trecho_sha256=sha(literal),
                    inicio=lo, fim=hi, linha=bruto.count("\n", 0, lo)+1, texto=literal,
                    vinculo_sqlite=vinculo)


def recuperar_trecho_original(conn, resultado, *, raiz=None):
    """Confirma uma passagem ou devolve o motivo da recusa, sem repetir a consulta."""
    return Verificador(conn, raiz or Path.cwd()).verificar(resultado)
