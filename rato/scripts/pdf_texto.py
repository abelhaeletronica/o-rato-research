"""Preflight conservador da camada textual; nunca altera o PDF de origem."""

from __future__ import annotations

from collections import defaultdict
from io import BytesIO
from pathlib import Path
import hashlib
import json
import os
import tempfile
import unicodedata
import sys
import threading

VERSAO = 1
PDFIUM_LOCK = threading.RLock()


class PDFInseguro(ValueError):
    pass


class PDFRequerOCR(PDFInseguro):
    pass


class FonteSemCmap(PDFRequerOCR):
    pass


def sha256(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


def gravar_json(caminho: Path, dados: dict) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    fd, nome = tempfile.mkstemp(dir=caminho.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as arquivo:
            json.dump(dados, arquivo, ensure_ascii=False, indent=2)
        os.replace(nome, caminho)
    finally:
        Path(nome).unlink(missing_ok=True)


def dependencias():
    try:
        from fontTools.ttLib import TTFont
        from pypdf import PdfReader, PdfWriter
        from pypdf._cmap import _parse_to_unicode
        from pypdf.generic import ContentStream, DecodedStreamObject, NameObject
        import pypdfium2
    except ImportError as erro:
        raise PDFInseguro(
            f"Preflight PDF indisponivel em {sys.executable}: falta {erro.name}. "
            "Instale as dependencias de rato/scripts/requirements-pdf.txt nesse Python; "
            "nenhuma ficha ou embedding foi gerado."
        ) from erro
    return TTFont, PdfReader, PdfWriter, _parse_to_unicode, ContentStream, DecodedStreamObject, NameObject, pypdfium2


def mapear_glifos(fonte, usados: set[int], TTFont) -> dict[int, set[str]]:
    if fonte.get("/Encoding") != "/Identity-H":
        raise PDFRequerOCR("Fonte composta sem Identity-H: requer OCR ou revisao.")
    descendente = fonte["/DescendantFonts"][0].get_object()
    if descendente.get("/Subtype") != "/CIDFontType2":
        raise PDFRequerOCR("Fonte composta sem TrueType: requer OCR ou revisao.")
    descritor = descendente.get("/FontDescriptor")
    if descritor is None:
        raise PDFRequerOCR("Fonte composta sem descritor: requer revisao.")
    descritor = descritor.get_object()
    if "/FontFile2" not in descritor:
        raise PDFRequerOCR("Fonte composta nao embutida: requer OCR ou revisao.")
    with TTFont(BytesIO(descritor["/FontFile2"].get_data())) as ttf:
        if "cmap" not in ttf:
            raise FonteSemCmap("Fonte TrueType sem tabela cmap: requer OCR ou revisao.")
        inverso = defaultdict(set)
        for tabela in ttf["cmap"].tables:
            if tabela.isUnicode():
                for ponto, glifo in tabela.cmap.items():
                    if 0 <= ponto <= 0x10FFFF and not 0xD800 <= ponto <= 0xDFFF:
                        inverso[ttf.getGlyphID(glifo)].add(chr(ponto))
    cidmap = descendente.get("/CIDToGIDMap", "/Identity")
    dados = None if cidmap == "/Identity" else cidmap.get_object().get_data()
    resultado = {}
    for cid in usados:
        if dados is not None and 2 * cid + 2 > len(dados):
            raise PDFInseguro("CIDToGIDMap incompleto: requer revisao.")
        gid = cid if dados is None else int.from_bytes(dados[2 * cid:2 * cid + 2], "big")
        resultado[cid] = inverso[gid] if gid else set()
    return resultado


def decidir_mapeamento(atual: str | None, candidatos: set[str]) -> str:
    # Aliases Unicode e ligaturas validas nao sao defeitos da fonte.
    if atual and any(unicodedata.normalize("NFKC", atual) == unicodedata.normalize("NFKC", c)
                     for c in candidatos):
        return atual
    if len(candidatos) != 1:
        raise PDFRequerOCR("Glifo sem correspondencia Unicode univoca: requer OCR ou revisao.")
    novo = next(iter(candidatos))
    if unicodedata.category(novo).startswith("C"):
        raise PDFInseguro("Mapeamento para caractere de controle: requer revisao.")
    return novo


def serializar_cmap(mapa: dict[str, str]) -> bytes:
    pares = [f"<{ord(cid):04X}> <{texto.encode('utf-16-be').hex().upper()}>"
             for cid, texto in sorted(mapa.items()) if isinstance(cid, str) and len(cid) == 1]
    linhas = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
              "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
              "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
              "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
    for i in range(0, len(pares), 100):
        lote = pares[i:i + 100]
        linhas.extend([f"{len(lote)} beginbfchar", *lote, "endbfchar"])
    linhas.extend(["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"])
    return ("\n".join(linhas) + "\n").encode("ascii")


def preparar_pdf(origem: Path, destino: Path) -> tuple[Path, dict]:
    """Inspeciona apenas glifos usados, inclusive em Form XObjects."""
    TTFont, Reader, Writer, parse_cmap, ContentStream, Stream, Name, pdfium = dependencias()
    if origem.resolve() == destino.resolve():
        raise PDFInseguro("A recuperacao exige uma copia; nao pode sobrescrever o PDF original.")
    hash_original = sha256(origem)
    leitor = Reader(origem)
    if leitor.is_encrypted:
        raise PDFInseguro("PDF criptografado: requer revisao antes de converter.")
    fontes = {}
    caracteres = 0

    def percorrer(conteudo, recursos, ativos, herdada=None):
        nonlocal caracteres
        fonte = herdada
        pilha = []
        for args, op in ContentStream(conteudo, leitor).operations:
            if op == b"q":
                pilha.append(fonte)
            elif op == b"Q":
                fonte = pilha.pop() if pilha else herdada
            elif op == b"Tf":
                try:
                    fonte = recursos["/Font"][args[0]].get_object()
                except KeyError as erro:
                    # Nao adivinhar a fonte removendo bytes do nome: isso
                    # poderia validar texto com o mapeamento de outra fonte.
                    raise PDFRequerOCR(
                        f"Referencia de fonte ausente nos recursos: {str(args[0])!r}; "
                        "requer OCR ou revisao."
                    ) from erro
            elif op == b"Do":
                objeto = recursos["/XObject"][args[0]].get_object()
                if objeto.get("/Subtype") == "/Form":
                    if id(objeto) in ativos:
                        raise PDFInseguro("Form XObject recursivo: requer revisao.")
                    percorrer(objeto, objeto.get("/Resources", recursos), ativos | {id(objeto)}, fonte)
            elif op in (b"Tj", b"TJ", b"'", b'"'):
                if fonte is None:
                    raise PDFInseguro("Texto sem fonte identificada.")
                partes = args[0] if op == b"TJ" else [args[-1]]
                item = fontes.setdefault(id(fonte), {"fonte": fonte, "usados": set()})
                for parte in partes:
                    if not isinstance(parte, (str, bytes)):
                        continue
                    dados = parte.original_bytes if isinstance(parte, str) else parte
                    caracteres += len(dados)
                    if fonte.get("/Subtype") == "/Type0":
                        if len(dados) % 2:
                            raise PDFInseguro("Codigo de caractere incompleto.")
                        item["usados"].update(int.from_bytes(dados[i:i + 2], "big")
                                              for i in range(0, len(dados), 2))

    for pagina in leitor.pages:
        percorrer(pagina.get_contents(), pagina.get("/Resources", {}), set())
    if not caracteres:
        raise PDFRequerOCR("PDF sem camada textual: requer OCR antes de fichar.")
    relatorio = {"versao": VERSAO, "pdf": str(origem.resolve()), "pdf_sha256": hash_original,
                 "paginas": len(leitor.pages), "alteracoes": [], "fontes_simples": 0}
    alteradas = []
    for item in fontes.values():
        fonte = item["fonte"]
        if fonte.get("/Subtype") != "/Type0":
            relatorio["fontes_simples"] += 1
            continue
        mapa, _ = parse_cmap(fonte)
        try:
            candidatos = mapear_glifos(fonte, item["usados"], TTFont)
        except FonteSemCmap:
            # Fontes subsetadas podem omitir cmap e manter o mapa do PDF.
            # Preservar ToUnicode nao equivale a validar o desenho dos glifos.
            for cid in item["usados"]:
                atual = mapa.get(chr(cid))
                if not atual or any(c == '\ufffd' or unicodedata.category(c).startswith('C') for c in atual):
                    raise PDFRequerOCR(
                        "Fonte sem tabela cmap e sem ToUnicode valido para todos os caracteres usados: requer OCR ou revisao."
                    )
            relatorio.setdefault("fontes_tounicode_preservado", []).append(str(fonte.get("/BaseFont")))
            continue
        mudancas = []
        for cid in sorted(item["usados"]):
            atual = mapa.get(chr(cid))
            novo = decidir_mapeamento(atual, candidatos[cid])
            if novo != atual:
                mapa[chr(cid)] = novo
                mudancas.append({"cid": cid, "antes": atual, "depois": novo})
        if mudancas:
            alteradas.append((fonte, mapa))
            relatorio["alteracoes"].append({"fonte": str(fonte.get("/BaseFont")), "glifos": mudancas})
    if not alteradas:
        if sha256(origem) != hash_original:
            raise PDFInseguro("PDF modificado durante o diagnostico.")
        relatorio["status"] = "sem-defeito-detectado"
        return origem, relatorio
    for fonte, mapa in alteradas:
        stream = Stream()
        stream.set_data(serializar_cmap(mapa))
        fonte[Name("/ToUnicode")] = stream
    escritor = Writer(clone_from=leitor)
    escritor.write(destino)
    # A recuperacao textual nao pode modificar nenhum pixel da pagina.
    with PDFIUM_LOCK, pdfium.PdfDocument(origem) as antes, pdfium.PdfDocument(destino) as depois:
        for i in range(len(antes)):
            a, b = antes[i], depois[i]
            try:
                ba, bb = a.render(scale=1), b.render(scale=1)
                try:
                    if ba.to_pil().tobytes() != bb.to_pil().tobytes():
                        raise PDFInseguro(f"Recuperacao alterou a imagem da pagina {i + 1}.")
                finally:
                    ba.close()
                    bb.close()
            finally:
                a.close()
                b.close()
    relatorio["status"] = "recuperado"
    if sha256(origem) != hash_original:
        raise PDFInseguro("PDF modificado durante a recuperacao.")
    return destino, relatorio


def caminho_relatorio(md: Path) -> Path:
    return md.parent / ".docling-current" / "preflight" / f"{md.name}.json"


def registrar_verificacao(md: Path, relatorio: dict) -> None:
    gravar_json(caminho_relatorio(md), {**relatorio, "md_sha256": sha256(md)})


def registrar_revisao_externa(md: Path, meta: dict, raiz: Path, extrator: str) -> None:
    """Registra confirmacao humana explicita, sem certificar extracao automatica."""
    if not extrator.strip():
        raise ValueError("Informe o extrator do Markdown revisado.")
    pdf = localizar_pdf(md, meta, raiz)
    if pdf is None:
        raise PDFInseguro("Revisao externa exige PDF de origem identificado.")
    registrar_verificacao(md, {
        "versao": VERSAO, "status": "revisado-externamente",
        "pdf": str(pdf.resolve()), "pdf_sha256": sha256(pdf),
        "extrator": extrator.strip(), "confirmacao": "usuario",
    })


def _esta_dentro_da_raiz(caminho: Path, raiz_real: Path) -> bool:
    """Confere se o caminho resolvido permanece dentro da raiz autorizada."""
    p = caminho.resolve()
    dentro = p.is_relative_to(raiz_real)
    if p.is_file() and not dentro:
        # macOS pode resolver nomes equivalentes com representacoes Unicode
        # distintas. Confere a identidade real dos ancestrais, sem normalizar
        # nomes que poderiam ser arquivos diferentes em outro filesystem.
        try:
            dentro = any(pai.samefile(raiz_real) for pai in p.parents)
        except OSError:
            dentro = False
    return dentro and p.is_file()


def localizar_pdf(md: Path, meta: dict, raiz: Path) -> Path | None:
    raiz_real = raiz.resolve()
    fonte = meta.get("fonte")
    if isinstance(fonte, str) and fonte.lower().endswith(".pdf"):
        p = Path(fonte)
        p = (p if p.is_absolute() else raiz / p).resolve()
        if not _esta_dentro_da_raiz(p, raiz_real):
            raise PDFInseguro("PDF declarado ausente ou fora da biblioteca; origem nao verificada.")
        return p
    nomes = {md.stem, md.stem.removesuffix("-limpo")}
    encontrados = [p for pasta in (raiz / "fontes" / "PDF", raiz / "PDF")
                   for p in pasta.rglob("*")
                   if p.is_file() and p.suffix.lower() == ".pdf" and p.stem in nomes]
    for candidato in encontrados:
        if not _esta_dentro_da_raiz(candidato, raiz_real):
            raise PDFInseguro("PDF encontrado fora da biblioteca; origem nao verificada.")
    if len(encontrados) > 1:
        raise PDFInseguro("Mais de um PDF corresponde ao Markdown; declare fonte no frontmatter.")
    return encontrados[0] if encontrados else None


def verificar_markdown(md: Path, meta: dict, raiz: Path) -> bool:
    """Retorna True se o Markdown precisou ser reconvertido."""
    pdf = localizar_pdf(md, meta, raiz)
    if pdf is None:
        return False
    try:
        cache = json.loads(caminho_relatorio(md).read_text())
    except (OSError, ValueError):
        cache = {}
    if not isinstance(cache, dict):
        cache = {}
    if (cache.get("status") in {"recuperado", "sem-defeito-detectado", "ocr", "revisado-externamente", "validado-cobertura"}
            and cache.get("versao") == VERSAO and cache.get("pdf_sha256") == sha256(pdf)
            and cache.get("md_sha256") == sha256(md)):
        return False
    md_hash = sha256(md)
    with tempfile.TemporaryDirectory(prefix="rato-preflight-") as pasta:
        preparado, relatorio = preparar_pdf(pdf, Path(pasta) / pdf.name)
        if preparado == pdf:
            if sha256(md) != md_hash:
                raise PDFInseguro("Markdown modificado durante o diagnostico.")
            registrar_verificacao(md, relatorio)
            return False
    from argparse import Namespace
    from converter import converter_pdf, docling_padrao, TIMEOUT_PADRAO
    print(f"    -> Camada textual defeituosa: recuperando {pdf.name}", flush=True)
    args = Namespace(saida=md.parent, forcar=True, docling=docling_padrao(),
                     device="cpu", com_ocr=False, timeout=TIMEOUT_PADRAO)
    status, detalhe = converter_pdf(pdf, md, args)
    if status != "ok":
        raise PDFInseguro(f"Recuperacao nao publicada: {detalhe}")
    return True
