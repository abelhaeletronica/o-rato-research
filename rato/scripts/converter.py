#!/usr/bin/env python3
"""
Converter PDFs para Markdown com Docling.

Uso:
    python rato/scripts/converter.py arquivo.pdf
    python rato/scripts/converter.py pasta-com-pdfs --saida .
    python rato/scripts/converter.py pasta-com-pdfs --limite 5
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from copy import copy
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

import yaml

from documentos_rato import gravar_json_documental
from config_rato import REPO_ROOT, TEXTOS_ENTRADA_PADRAO, TEXTOS_POR_LIMPAR_PADRAO

from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t
from pdf_texto import (
    pdf_para_reconversao, preparar_pdf, registrar_verificacao, sha256, PDFInseguro, PDFRequerOCR,
    PDFIUM_LOCK, VERSAO,
)


DOCLING_CANDIDATOS = (
    Path.home() / ".venvs/docling-md-py312/bin/docling",
)


def docling_padrao() -> Path:
    if os.environ.get("DOCLING_BIN"):
        return Path(os.environ["DOCLING_BIN"]).expanduser()

    if encontrado := shutil.which("docling"):
        return Path(encontrado)

    for candidato in DOCLING_CANDIDATOS:
        if candidato.exists():
            return candidato

    return Path("docling")


DOCLING_PADRAO = docling_padrao()
TIMEOUT_PADRAO = 1200


def slug(texto: str, max_len: int = 140) -> str:
    texto = re.sub(r"[/:\\]+", " - ", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    texto = texto.strip(" .")
    return texto[:max_len].rstrip(" .") or "documento"


def listar_pdfs(entrada: Path, recursivo: bool) -> list[Path]:
    if entrada.is_file():
        return [entrada] if entrada.suffix.lower() == ".pdf" else []

    if recursivo:
        return sorted({*entrada.rglob("*.pdf"), *entrada.rglob("*.PDF")})
    return sorted({*entrada.glob("*.pdf"), *entrada.glob("*.PDF")})


def destino_pdf_unico(pdf: Path, saida: Path) -> Path:
    return saida / f"{slug(pdf.stem)}.md"


def destino_markdown(pdf: Path, entrada: Path, saida: Path) -> Path:
    if entrada.is_file():
        return destino_pdf_unico(pdf, saida)

    rel = pdf.relative_to(entrada)
    digest = hashlib.sha1(str(rel).encode("utf-8")).hexdigest()[:8]
    partes_pai = rel.parts[:-1]
    prefixo = slug(" - ".join(partes_pai), 80) if partes_pai else ""
    nome = f"{prefixo} - {slug(pdf.stem, 110)} - {digest}.md" if prefixo else (
        f"{slug(pdf.stem, 130)} - {digest}.md"
    )
    return saida / nome


@lru_cache(maxsize=4)
def prefixo_docling(binario: str) -> list[str]:
    ajuda = subprocess.run([binario, "--help"], text=True, capture_output=True, timeout=120)
    if ajuda.returncode:
        raise PDFInseguro(f"Nao foi possivel consultar o Docling: {ajuda.stderr[-500:]}")
    return [binario, "convert"] if "convert-remote" in ajuda.stdout else [binario]


def montar_comando_docling(pdf: Path, tmp_output: Path, args: argparse.Namespace, device: str) -> list[str]:
    cmd = [
        *prefixo_docling(str(args.docling)),
        "--from",
        "pdf",
        "--to",
        "md",
        "--to",
        "json",
        "--enrich-formula",
        "--device",
        device,
    ]
    if not args.com_ocr:
        cmd.append("--no-ocr")
    elif getattr(args, "forcar_ocr", False):
        cmd.append("--force-ocr")
    cmd.extend([
        "--image-export-mode",
        "referenced",
        "--output",
        str(tmp_output),
        str(pdf),
    ])
    return cmd


def rodar_docling(cmd: list[str], args: argparse.Namespace) -> Optional[subprocess.CompletedProcess[str]]:
    try:
        return subprocess.run(
            cmd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=args.timeout,
        )
    except subprocess.TimeoutExpired:
        return None


def erro_mps_float64(saida: str) -> bool:
    return "MPS framework doesn't support float64" in saida


def publicar_evidencia(destino: Path, json_docling: Path) -> None:
    documento = json.loads(json_docling.read_text(encoding="utf-8"))
    if not isinstance(documento, dict) or not isinstance(documento.get("texts"), list):
        raise ValueError("JSON estrutural sem texts")
    cache = destino.parent / ".docling-current" / "evidencias"
    evidencia = cache / f"{destino.name}.json"
    dados = {"versao": 1, "sha256": hashlib.sha256(destino.read_bytes()).hexdigest(),
             "documento": documento}
    gravar_json_documental(evidencia, dados, indent=None)


def destino_asset_pdf(destino: Path, relativo: Path) -> tuple[Path, Path]:
    pastas_fluxo = {REPO_ROOT / TEXTOS_POR_LIMPAR_PADRAO,
                    REPO_ROOT / TEXTOS_ENTRADA_PADRAO}
    compartilhado = destino.parent.resolve() in {p.resolve() for p in pastas_fluxo}
    final = (REPO_ROOT if compartilhado else destino.parent) / relativo
    link = Path("..") / relativo if compartilhado else relativo
    return final, link


def converter_pdf(pdf: Path, destino: Path, args: argparse.Namespace) -> tuple[str, str]:
    # Uma interrupção após a promoção do Markdown pode deixar a relação P6
    # pendente. A retomada confere novamente o artefacto material antes do skip.
    if destino.is_file() and destino.resolve().is_relative_to(REPO_ROOT.resolve()):
        try:
            partes = destino.read_text(encoding="utf-8").split("---", 2)
            meta_existente = yaml.safe_load(partes[1]) if len(partes) == 3 else None
            if (isinstance(meta_existente, dict) and meta_existente.get("doc_uid")
                    and isinstance(meta_existente.get("fonte-original"), dict)
                    and meta_existente["fonte-original"].get("sha256") == sha256(pdf)):
                from identidade_documental.operacao import registrar_conversao_pdf
                registrar_conversao_pdf(REPO_ROOT, pdf, destino, meta_existente["fonte-original"]["sha256"])
        except (OSError, ValueError, yaml.YAMLError) as erro:
            return "fail", f"Registro P6 da conversão pendente: {erro}"
    if destino.exists() and destino.stat().st_size > 1000 and not args.forcar:
        return "skip", "arquivo já existe"
    destino.parent.mkdir(parents=True, exist_ok=True)
    original = destino.read_bytes() if destino.exists() else None
    try:
        with tempfile.TemporaryDirectory(prefix=".conversao-", dir=destino.parent) as pasta:
            pasta = Path(pasta)
            local = copy(args)
            local.saida = pasta
            try:
                preparado, relatorio = preparar_pdf(pdf, pasta / pdf.name)
            except PDFRequerOCR as erro:
                if not getattr(args, "com_ocr", False):
                    raise
                preparado = pdf
                relatorio = {"versao": VERSAO, "pdf": str(pdf.resolve()), "pdf_sha256": sha256(pdf),
                             "status": "ocr", "motivo": str(erro), "alteracoes": []}
                local.forcar_ocr = True
            print(f"  Preflight PDF: {relatorio['status']}", flush=True)
            candidato = pasta / destino.name
            status, detalhe = _converter_docling(preparado, candidato, local)
            if status != "ok":
                return status, detalhe
            evidencia_path = pasta / ".docling-current" / "evidencias" / f"{candidato.name}.json"
            evidencia = json.loads(evidencia_path.read_text(encoding="utf-8"))
            validar_cobertura(preparado, evidencia["documento"], ocr=relatorio["status"] == "ocr")
            texto = candidato.read_text(encoding="utf-8")
            if not texto.strip():
                raise PDFInseguro("Markdown vazio: requer revisao antes de fichar.")
            if "\ufffd" in texto:
                raise PDFInseguro("Markdown contem caracteres de substituicao: requer revisao antes de fichar.")
            if "formula-not-decoded" in texto:
                paginas_formula = sorted({
                    prov["page_no"]
                    for item in evidencia["documento"].get("texts", [])
                    if item.get("label") == "formula" and not item.get("text", "").strip()
                    for prov in item.get("prov", [])
                })
                raise PDFInseguro(
                    f"Formulas nao decodificadas nas paginas {paginas_formula}: requer revisao antes de fichar."
                )
            for link in re.findall(r"!\[[^\]]*\]\(([^)]+)\)", texto):
                imagem = Path(unquote(link))
                imagem = imagem if imagem.is_absolute() else candidato.parent / imagem
                if not imagem.resolve().is_relative_to(pasta.resolve()) or not imagem.is_file():
                    raise PDFInseguro(f"Imagem da conversao ausente ou fora da pasta temporaria: {link}")
                relativo = Path("assets") / destino.stem / relatorio["pdf_sha256"] / imagem.name
                final, link_final = destino_asset_pdf(destino, relativo)
                final.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(imagem, final)
                texto = texto.replace(f"]({link})", f"]({link_final.as_posix()})")
            meta = {}
            if original and original.startswith(b"---\n"):
                partes = original.decode("utf-8").split("---", 2)
                if len(partes) == 3:
                    meta = yaml.safe_load(partes[1]) or {}
            if not isinstance(meta, dict):
                raise PDFInseguro("Frontmatter existente invalido.")
            for campo in ("integridade-md", "conversao"):
                meta.pop(campo, None)
            from identidade_documental.producao import metadados_origem

            meta = metadados_origem(meta, pdf, relatorio["pdf_sha256"], novo=original is None)
            meta["conversao"] = {"preflight": relatorio["status"], "pdf-sha256": relatorio["pdf_sha256"]}
            candidato.write_text("---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
                                  + "---\n\n" + texto, encoding="utf-8")
            if sha256(pdf) != relatorio["pdf_sha256"]:
                raise PDFInseguro("PDF modificado durante a conversao.")
            atual = destino.read_bytes() if destino.exists() else None
            if atual != original:
                raise PDFInseguro("Markdown modificado durante a conversao; publicacao cancelada.")
            if original is not None:
                backup = destino.parent / ".docling-current" / "antes-recuperacao"
                backup.mkdir(parents=True, exist_ok=True)
                (backup / f"{destino.name}.{hashlib.sha256(original).hexdigest()}.bak").write_bytes(original)
            estrutura = pasta / "evidencia.json"
            estrutura.write_text(json.dumps(evidencia["documento"], ensure_ascii=False), encoding="utf-8")
            # Prepara os auxiliares antes de publicar o Markdown validado.
            publicar_evidencia(candidato, estrutura)
            registrar_verificacao(candidato, relatorio)
            for categoria in ("evidencias", "preflight"):
                final_cache = destino.parent / ".docling-current" / categoria / f"{destino.name}.json"
                final_cache.parent.mkdir(parents=True, exist_ok=True)
                (pasta / ".docling-current" / categoria / f"{candidato.name}.json").replace(final_cache)
            candidato.replace(destino)
            if meta.get("doc_uid") and isinstance(meta.get("fonte-original"), dict):
                from identidade_documental.operacao import registrar_conversao_pdf
                registrar_conversao_pdf(REPO_ROOT, pdf, destino, relatorio["pdf_sha256"])
            return "ok", ""
    except Exception as erro:
        return "fail", f"Preflight/conversao bloqueados: {erro}"


def verificar_markdown(md: Path, meta: dict, raiz: Path) -> bool:
    """Retorna True se o Markdown precisou ser reconvertido."""
    pdf = pdf_para_reconversao(md, meta, raiz)
    if pdf is None:
        return False
    print(f"    -> Camada textual defeituosa: recuperando {pdf.name}", flush=True)
    args = argparse.Namespace(saida=md.parent, forcar=True, docling=docling_padrao(),
                              device="cpu", com_ocr=False, timeout=TIMEOUT_PADRAO)
    status, detalhe = converter_pdf(pdf, md, args)
    if status != "ok":
        raise PDFInseguro(f"Recuperacao nao publicada: {detalhe}")
    return True


def validar_cobertura(pdf: Path, documento: dict, ocr: bool = False) -> None:
    """Rejeita paginas perdidas; a metrica nao certifica semantica nem ordem."""
    import pypdfium2
    from collections import Counter, defaultdict
    # O Docling normalmente descarta esta linha editorial, que nao integra o
    # conteudo do livro e pode ser a maior parte do texto de folhas preliminares.
    linha_producao = re.compile(r"GRASSENI-Pi-226\.qxd\s+\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}\s+[AP]M\s+Page\s+[ivxlcdm]+", re.IGNORECASE)
    paginas = defaultdict(list)
    for item in documento.get("texts", []):
        for prov in item.get("prov", []):
            paginas[prov["page_no"]].append(item["text"])
    for tabela in documento.get("tables", []):
        for prov in tabela.get("prov", []):
            paginas[prov["page_no"]].extend(c["text"] for c in tabela["data"]["table_cells"])
    if ocr and not any("".join(textos).strip() for textos in paginas.values()):
        raise PDFInseguro("OCR nao retornou texto; requer revisao.")
    with PDFIUM_LOCK, pypdfium2.PdfDocument(pdf) as fonte:
        if len(documento.get("pages", {})) != len(fonte):
            raise PDFInseguro("Docling nao retornou todas as paginas.")
        for i in range(len(fonte)):
            pagina = fonte[i]
            texto = pagina.get_textpage()
            try:
                texto_entrada = linha_producao.sub("", texto.get_text_range())
                entrada = Counter(c.lower() for c in texto_entrada if c.isalpha())
                saida = Counter(c.lower() for c in " ".join(paginas[i + 1]) if c.isalpha())
                # OCR pode corrigir caracteres de uma camada textual defeituosa;
                # comparar sua identidade seria inadequado. Ainda assim, perder
                # uma pagina inteira (ou a maior parte de seu texto) exige revisao.
                if ocr and entrada and (
                    not saida or (entrada.total() >= 100 and saida.total() < entrada.total() * 0.5)
                ):
                    raise PDFInseguro(f"Perda textual suspeita no OCR da pagina {i + 1}; requer revisao.")
                if not ocr and entrada and (
                    (entrada.total() >= 300 and (entrada - saida).total() / entrada.total() > 0.10)
                    or (entrada.total() < 300 and (entrada - saida).total() > 25)
                ):
                    raise PDFInseguro(f"Perda textual suspeita na pagina {i + 1}; requer revisao.")
            finally:
                texto.close()
                pagina.close()


def _converter_docling(pdf: Path, destino: Path, args: argparse.Namespace) -> tuple[str, str]:

    # Os links relativos das imagens partem da pasta do Markdown candidato.
    tmp_output = destino.parent
    tmp_output.mkdir(parents=True, exist_ok=True)
    produzido = tmp_output / f"{pdf.stem}.md"
    estrutura = tmp_output / f"{pdf.stem}.json"
    estrutura.unlink(missing_ok=True)
    if produzido.exists():
        produzido.unlink()

    cmd = montar_comando_docling(pdf, tmp_output, args, args.device)
    resultado = rodar_docling(cmd, args)
    if resultado is None:
        return "timeout", f"excedeu {args.timeout}s"

    if (
        not produzido.exists()
        and args.device == "auto"
        and erro_mps_float64(resultado.stdout or "")
    ):
        if produzido.exists():
            produzido.unlink()
        cmd_cpu = montar_comando_docling(pdf, tmp_output, args, "cpu")
        resultado_cpu = rodar_docling(cmd_cpu, args)
        if resultado_cpu is None:
            return "timeout", f"excedeu {args.timeout}s ao repetir em CPU"
        resultado = resultado_cpu

    # Older CLIs may reject the extra format; processing errors are not retried.
    mensagem = (resultado.stdout or "").lower()
    if resultado.returncode != 0 and "json" in mensagem and (
        "invalid value" in mensagem or "invalid choice" in mensagem
    ):
        cmd_md = montar_comando_docling(pdf, tmp_output, args, args.device)
        indice = cmd_md.index("json")
        del cmd_md[indice - 1:indice + 1]
        resultado = rodar_docling(cmd_md, args)
        if resultado is None:
            return "timeout", f"excedeu {args.timeout}s"

    if resultado.returncode == 0 and produzido.exists():
        destino.parent.mkdir(parents=True, exist_ok=True)
        cache_anterior = destino.parent / ".docling-current" / "evidencias" / f"{destino.name}.json"
        cache_anterior.unlink(missing_ok=True)
        produzido.replace(destino)
        try:
            publicar_evidencia(destino, estrutura)
        except (OSError, ValueError, TypeError) as erro:
            print(f"  Aviso: Markdown gerado sem evidencia estrutural: {erro}")
            return "ok", f"Markdown gerado sem evidencia estrutural: {erro}"
        finally:
            try:
                estrutura.unlink(missing_ok=True)
            except OSError as erro:
                print(f"  Aviso: JSON temporario nao removido: {erro}")
        return "ok", ""

    detalhe = (resultado.stdout or "")[-2000:].replace("\n", "\\n")
    return "fail", detalhe


def main() -> int:
    aplicar_idioma_cli()
    parser = argparse.ArgumentParser(description=t("converter.cli.desc"))
    parser.add_argument("entrada", type=Path, help=t("converter.cli.entrada"))
    parser.add_argument("--saida", type=Path, default=Path("textos-por-limpar"), help=t("converter.cli.saida"))
    parser.add_argument("--docling", type=Path, default=DOCLING_PADRAO, help=t("converter.cli.docling"))
    parser.add_argument(
        "--device",
        choices=("auto", "cpu", "cuda", "mps", "xpu"),
        default="auto",
        help=t("converter.cli.device"),
    )
    parser.add_argument("--com-ocr", action="store_true", help=t("converter.cli.com_ocr"))
    parser.add_argument("--nao-recursivo", action="store_true", help=t("converter.cli.nao_recursivo"))
    parser.add_argument("--forcar", action="store_true", help=t("converter.cli.forcar"))
    parser.add_argument("--limite", type=int, default=0, help=t("converter.cli.limite"))
    parser.add_argument("--timeout", type=int, default=TIMEOUT_PADRAO, help=t("converter.cli.timeout"))
    parser.add_argument("--log", type=Path, default=Path("rato/logs/conversao-docling.tsv"))
    adicionar_argumento_idioma(parser)
    args = parser.parse_args()

    if args.timeout <= 0:
        parser.error(t("converter.err.timeout"))

    if not args.entrada.exists():
        parser.error(t("converter.err.entrada", entrada=args.entrada))
    if not args.docling.exists() and shutil.which(str(args.docling)) is None:
        parser.error(t("converter.err.docling", docling=args.docling))

    args.saida.mkdir(parents=True, exist_ok=True)
    args.log.parent.mkdir(parents=True, exist_ok=True)

    pdfs = listar_pdfs(args.entrada, recursivo=not args.nao_recursivo)
    if args.limite:
        pdfs = pdfs[: args.limite]
    if not pdfs:
        print(t("converter.msg.nenhum_pdf", entrada=args.entrada))
        return 0

    print(t("converter.msg.encontrados", qtd=len(pdfs)))
    print(t("converter.msg.saida", saida=args.saida.resolve()))
    print(f"Docling: {args.docling}")

    falhas = 0
    with args.log.open("a", encoding="utf-8") as log:
        for indice, pdf in enumerate(pdfs, start=1):
            destino = destino_markdown(pdf, args.entrada, args.saida)
            print(f"[{indice}/{len(pdfs)}] {pdf.name}", flush=True)
            status, detalhe = converter_pdf(pdf, destino, args)
            if status not in {"ok", "skip"}:
                falhas += 1
            print(f"  {status}: {destino.name}", flush=True)
            log.write(f"{status}\t{pdf}\t{destino}\n")
            if detalhe:
                print(t("converter.msg.detalhe", detalhe=detalhe), flush=True)
                log.write(f"detail\t{pdf}\t{detalhe}\n")
            log.flush()

    return 1 if falhas else 0


if __name__ == "__main__":
    raise SystemExit(main())
