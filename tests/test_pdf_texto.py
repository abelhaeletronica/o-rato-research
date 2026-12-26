import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
import unicodedata
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[1] / "rato" / "scripts")))
import converter
import limpar
import pdf_texto
import roer

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject,
)


def objeto(**campos):
    return DictionaryObject({NameObject('/' + k): v for k, v in campos.items()})


def stream(dados):
    resultado = DecodedStreamObject()
    resultado.set_data(dados)
    return resultado


def criar_pdf(path, mapa=None, *, ambiguo=False, cidmap=False, form=False, texto=True, sem_cmap=False):
    """Fonte sintetica: os testes nao dependem de nomes ou frases de um artigo."""
    ordem = ['.notdef', 'space', 'A', 'B', 'eacute']
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(ordem)
    cmap = {32: 'space', 160: 'space', 65: 'A', 66: 'B', 233: 'eacute'}
    if ambiguo:
        cmap[67] = 'A'
    fb.setupCharacterMap(cmap)
    glifos = {}
    for i, nome in enumerate(ordem):
        pen = TTGlyphPen(None)
        if nome != 'space':
            pen.moveTo((50, 0))
            pen.lineTo((300 + 20 * i, 0))
            pen.lineTo((300 + 20 * i, 700))
            pen.closePath()
        glifos[nome] = pen.glyph()
    fb.setupGlyf(glifos)
    fb.setupHorizontalMetrics({nome: (600, 0) for nome in ordem})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({'familyName': 'TestFont', 'styleName': 'Regular',
                       'uniqueFontIdentifier': 'TestFont-Regular',
                       'fullName': 'TestFont Regular', 'psName': 'TestFont-Regular'})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupPost()
    if sem_cmap:
        del fb.font['cmap']
    buf = BytesIO()
    fb.save(buf)
    w = PdfWriter()
    page = w.add_blank_page(300, 300)
    desc = objeto(Type=NameObject('/FontDescriptor'), FontName=NameObject('/TestFont'),
                  Flags=NumberObject(4), FontBBox=ArrayObject([NumberObject(x) for x in (0, -200, 700, 800)]),
                  ItalicAngle=NumberObject(0), Ascent=NumberObject(800), Descent=NumberObject(-200),
                  CapHeight=NumberObject(700), StemV=NumberObject(80),
                  FontFile2=w._add_object(stream(buf.getvalue())))
    cid = objeto(Type=NameObject('/Font'), Subtype=NameObject('/CIDFontType2'),
                 BaseFont=NameObject('/TestFont'), FontDescriptor=w._add_object(desc),
                 DW=NumberObject(600), CIDToGIDMap=NameObject('/Identity'))
    if cidmap:
        cid[NameObject('/CIDToGIDMap')] = w._add_object(stream(b'\x00\x00\x00\x01\x00\x03\x00\x02\x00\x04'))
    font = objeto(Type=NameObject('/Font'), Subtype=NameObject('/Type0'),
                  BaseFont=NameObject('/TestFont'), Encoding=NameObject('/Identity-H'),
                  DescendantFonts=ArrayObject([w._add_object(cid)]))
    if mapa is not None:
        font[NameObject('/ToUnicode')] = w._add_object(stream(pdf_texto.serializar_cmap(mapa)))
    resources = objeto(Font=objeto(F1=w._add_object(font)))
    contents = b'BT /F1 20 Tf 20 100 Td <0002000300040001> Tj ET' if texto else b''
    if form:
        xo = stream(contents)
        xo.update(objeto(Type=NameObject('/XObject'), Subtype=NameObject('/Form'),
                         BBox=ArrayObject([NumberObject(x) for x in (0, 0, 300, 300)]), Resources=resources))
        page[NameObject('/Resources')] = objeto(XObject=objeto(X1=w._add_object(xo)))
        page[NameObject('/Contents')] = w._add_object(stream(b'q /X1 Do Q'))
    else:
        page[NameObject('/Resources')] = resources
        page[NameObject('/Contents')] = w._add_object(stream(contents))
    w.write(path)


MAPA = {chr(1): ' ', chr(2): 'A', chr(3): 'B', chr(4): '\u00e9'}


LEITURA_VALIDA = (
    "LEITURA-BRUTA:\nMOVIMENTO: [Parte 1] texto.\n"
    "CONCEITOS-ESTRUTURANTES: [Parte 1] conceito.\n"
    "ZONAS-DENSAS: [Parte 1] zona.\nREFERÊNCIAS: [Parte 1] autor.\n"
    "PALAVRAS-CHAVE: ensaio"
)


class PDFTests(unittest.TestCase):
    def test_preserva_marcador_quadrado_declarado_no_pdf(self):
        self.assertEqual(pdf_texto.decidir_mapeamento("▪", {"\uf0a7"}), "▪")
        for atual, candidato in ((None, "\uf0a7"), ("A", "\uf0a7"), ("▪", "\uf0a8"),
                                 ("▪", "\x01")):
            with self.subTest(atual=atual, candidato=candidato), self.assertRaises(pdf_texto.PDFInseguro):
                pdf_texto.decidir_mapeamento(atual, {candidato})


    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.raiz = Path(self.tmp.name)
        self.pdf = self.raiz / 'qualquer-nome.pdf'
        self.copia = self.raiz / 'copia.pdf'

    def test_pdf_saudavel_nao_e_reescrito(self):
        criar_pdf(self.pdf, MAPA)
        antes = self.pdf.read_bytes()
        saida, rel = pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertEqual(saida, self.pdf)
        self.assertEqual(rel['alteracoes'], [])
        self.assertEqual(self.pdf.read_bytes(), antes)
        self.assertFalse(self.copia.exists())

    def test_referencia_fonte_com_nul_encaminha_ocr_so_quando_autorizado(self):
        criar_pdf(self.pdf, MAPA)
        escritor = PdfWriter(clone_from=self.pdf)
        escritor.pages[0][NameObject('/Contents')] = escritor._add_object(
            stream(b'BT /Font1#00 20 Tf 20 100 Td <0002> Tj ET'))
        escritor.write(self.pdf)
        antes = self.pdf.read_bytes()
        with self.assertRaisesRegex(pdf_texto.PDFRequerOCR, 'Referencia de fonte ausente'):
            pdf_texto.preparar_pdf(self.pdf, self.copia)
        for autorizado in (False, True):
            with self.subTest(ocr=autorizado):
                with patch.object(converter, '_converter_docling', return_value=('fail', 'simulado')) as executar:
                    status, detalhe = converter.converter_pdf(
                        self.pdf, self.raiz / 'x.md',
                        SimpleNamespace(forcar=False, com_ocr=autorizado))
                self.assertEqual(status, 'fail')
                if autorizado:
                    executar.assert_called_once()
                    self.assertTrue(executar.call_args.args[2].forcar_ocr)
                else:
                    executar.assert_not_called()
                    self.assertIn('Referencia de fonte ausente', detalhe)
        self.assertEqual(self.pdf.read_bytes(), antes)
        self.assertFalse(self.copia.exists())

    def test_fonte_sem_cmap_requer_ocr_e_preserva_original(self):
        criar_pdf(self.pdf, sem_cmap=True)
        antes = self.pdf.read_bytes()
        with self.assertRaisesRegex(pdf_texto.PDFRequerOCR, 'sem tabela cmap'):
            pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertEqual(self.pdf.read_bytes(), antes)
        self.assertFalse(self.copia.exists())

    def test_fonte_sem_cmap_so_encaminha_ao_docling_com_ocr_autorizado(self):
        criar_pdf(self.pdf, sem_cmap=True)
        md = self.raiz / 'x.md'
        for autorizado in (False, True):
            with self.subTest(ocr=autorizado):
                args = SimpleNamespace(forcar=False, com_ocr=autorizado)
                with patch.object(converter, '_converter_docling', return_value=('fail', 'simulado')) as executar:
                    status, detalhe = converter.converter_pdf(self.pdf, md, args)
                self.assertEqual(status, 'fail')
                if autorizado:
                    executar.assert_called_once()
                    self.assertEqual(executar.call_args.args[0], self.pdf)
                    self.assertTrue(executar.call_args.args[2].forcar_ocr)
                else:
                    executar.assert_not_called()
                    self.assertIn('sem tabela cmap', detalhe)
                self.assertFalse(md.exists())

    def test_fonte_sem_cmap_preserva_tounicode_completo(self):
        criar_pdf(self.pdf, MAPA, sem_cmap=True)
        antes = self.pdf.read_bytes()
        saida, rel = pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertEqual(saida, self.pdf)
        self.assertEqual(rel['fontes_tounicode_preservado'], ['/TestFont'])
        self.assertEqual(self.pdf.read_bytes(), antes)
        self.assertFalse(self.copia.exists())

    def test_fonte_sem_cmap_recusa_tounicode_incompleto_ou_invalido(self):
        for valor in (None, '', '\ufffd', '\x00'):
            with self.subTest(valor=valor):
                mapa = dict(MAPA)
                if valor is None:
                    del mapa[chr(2)]
                else:
                    mapa[chr(2)] = valor
                criar_pdf(self.pdf, mapa, sem_cmap=True)
                with self.assertRaises(pdf_texto.PDFRequerOCR):
                    pdf_texto.preparar_pdf(self.pdf, self.copia)

    def test_recupera_espaco_letra_errada_e_acento(self):
        criar_pdf(self.pdf, {**MAPA, chr(2): ' ', chr(3): 'X', chr(4): 'e'})
        antes = self.pdf.read_bytes()
        saida, rel = pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertEqual(rel['status'], 'recuperado')
        self.assertIn('AB\u00e9', PdfReader(saida).pages[0].extract_text())
        self.assertEqual(len(rel['alteracoes'][0]['glifos']), 3)
        self.assertEqual(self.pdf.read_bytes(), antes)

    def test_mapa_ausente_so_recupera_correspondencia_univoca(self):
        # Espaco/NBSP e ambiguo sem ToUnicode; nao escolher arbitrariamente.
        criar_pdf(self.pdf)
        with self.assertRaises(pdf_texto.PDFInseguro):
            pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertFalse(self.copia.exists())

    def test_mapa_parcial_recuperado(self):
        criar_pdf(self.pdf, {chr(1): ' '})
        saida, _ = pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertIn('AB\u00e9', PdfReader(saida).pages[0].extract_text())

    def test_alias_valido_preservado(self):
        criar_pdf(self.pdf, {**MAPA, chr(1): '\u00a0'}, ambiguo=True)
        saida, _ = pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertEqual(saida, self.pdf)

    def test_correspondencia_ambigua_bloqueia(self):
        criar_pdf(self.pdf, {**MAPA, chr(2): ' '}, ambiguo=True)
        with self.assertRaisesRegex(pdf_texto.PDFInseguro, 'univoca'):
            pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertFalse(self.copia.exists())

    def test_cid_to_gid_nao_identity(self):
        criar_pdf(self.pdf, MAPA, cidmap=True)
        saida, _ = pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertIn('BA\u00e9', PdfReader(saida).pages[0].extract_text())

    def test_fontes_em_form_xobject(self):
        criar_pdf(self.pdf, {**MAPA, chr(2): ' '}, form=True)
        _, rel = pdf_texto.preparar_pdf(self.pdf, self.copia)
        self.assertEqual(rel['status'], 'recuperado')

    def test_recusa_alterar_original(self):
        criar_pdf(self.pdf, MAPA)
        antes = self.pdf.read_bytes()
        with self.assertRaises(pdf_texto.PDFInseguro):
            pdf_texto.preparar_pdf(self.pdf, self.pdf)
        self.assertEqual(antes, self.pdf.read_bytes())

    def test_pdf_sem_texto_bloqueia(self):
        criar_pdf(self.pdf, MAPA, texto=False)
        with self.assertRaisesRegex(pdf_texto.PDFInseguro, 'OCR'):
            pdf_texto.preparar_pdf(self.pdf, self.copia)

    def test_reconversao_so_confirma_publicacao_bem_sucedida(self):
        md = self.raiz / 'x.md'
        with patch.object(converter, 'pdf_para_reconversao', return_value=self.pdf), \
                patch.object(converter, 'converter_pdf', return_value=('ok', '')) as converter_pdf:
            self.assertTrue(converter.verificar_markdown(md, {}, self.raiz))
            pdf, destino, args = converter_pdf.call_args.args
            self.assertEqual((pdf, destino), (self.pdf, md))
            self.assertEqual((args.device, args.forcar, args.com_ocr), ('cpu', True, False))
            converter_pdf.return_value = ('erro', 'falha simulada')
            with self.assertRaisesRegex(pdf_texto.PDFInseguro, 'falha simulada'):
                converter.verificar_markdown(md, {}, self.raiz)

    def test_cache_depende_dos_dois_arquivos(self):
        criar_pdf(self.pdf, MAPA)
        md = self.raiz / 'x.md'
        md.write_text('Texto revisado')
        _, rel = pdf_texto.preparar_pdf(self.pdf, self.copia)
        pdf_texto.registrar_verificacao(md, rel)
        meta = {'fonte': str(self.pdf)}
        with patch.object(pdf_texto, 'preparar_pdf', wraps=pdf_texto.preparar_pdf) as preparar:
            self.assertFalse(converter.verificar_markdown(md, meta, self.raiz))
            preparar.assert_not_called()
            md.write_text('Texto modificado')
            converter.verificar_markdown(md, meta, self.raiz)
            self.assertEqual(preparar.call_count, 1)
            criar_pdf(self.pdf, {**MAPA, chr(1): '\u00a0'})
            converter.verificar_markdown(md, meta, self.raiz)
            self.assertEqual(preparar.call_count, 2)

    def test_derivacao_preserva_validacao_ocr_e_edicao_externa_invalida(self):
        criar_pdf(self.pdf, MAPA, texto=False)
        md = self.raiz / 'x.md'
        md.write_text('Texto OCR')
        pdf_texto.registrar_verificacao(md, {
            'versao': pdf_texto.VERSAO, 'status': 'ocr',
            'pdf': str(self.pdf.resolve()), 'pdf_sha256': pdf_texto.sha256(self.pdf),
        })
        anterior = pdf_texto.sha256(md)
        md.write_text('Texto OCR limpo')
        self.assertTrue(pdf_texto.registrar_derivacao_markdown(md, anterior, 'limpeza'))
        anterior = pdf_texto.sha256(md)
        md.write_text('Texto OCR limpo e catalogado')
        self.assertTrue(pdf_texto.registrar_derivacao_markdown(md, anterior, 'catalogacao'))
        relatorio = json.loads(pdf_texto.caminho_relatorio(md).read_text())
        self.assertEqual([passo['etapa'] for passo in relatorio['derivacao']],
                         ['conversao', 'limpeza', 'catalogacao'])
        with patch.object(pdf_texto, 'preparar_pdf', side_effect=AssertionError):
            self.assertFalse(converter.verificar_markdown(md, {'fonte': str(self.pdf)}, self.raiz))
        md.write_text('Edicao externa')
        self.assertFalse(pdf_texto.registrar_derivacao_markdown(md, anterior, 'limpeza'))
        with self.assertRaises(pdf_texto.PDFRequerOCR):
            converter.verificar_markdown(md, {'fonte': str(self.pdf)}, self.raiz)

    def test_limpeza_in_place_nao_exige_descendencia(self):
        criar_pdf(self.pdf, MAPA, texto=False)
        md = self.raiz / 'x.md'
        md.write_text('Texto OCR')
        pdf_texto.registrar_verificacao(md, {
            'versao': pdf_texto.VERSAO, 'status': 'ocr',
            'pdf': str(self.pdf.resolve()), 'pdf_sha256': pdf_texto.sha256(self.pdf),
        })
        with patch.object(limpar, 'lamber', return_value='Texto OCR limpo'), \
             patch.object(limpar, 'carregar_evidencia', return_value=(None, None)):
            limpar.processar_arquivo(md, None, True, '-limpo', atualizar_integridade=False)
        relatorio = json.loads(pdf_texto.caminho_relatorio(md).read_text())
        self.assertNotEqual(relatorio['md_sha256'], pdf_texto.sha256(md))
        self.assertEqual(relatorio['derivacao'][-1]['etapa'], 'conversao')

    def test_mover_markdown_sem_relatorio_local_preserva_validacao(self):
        criar_pdf(self.pdf, MAPA, texto=False)
        origem = self.raiz / 'x.md'
        origem.write_text(f'---\nfonte: {self.pdf}\n---\nTexto OCR', encoding='utf-8')
        pdf_texto.registrar_verificacao(origem, {
            'versao': pdf_texto.VERSAO, 'status': 'ocr',
            'pdf': str(self.pdf.resolve()), 'pdf_sha256': pdf_texto.sha256(self.pdf),
        })
        destino = self.raiz / 'outra-pasta' / 'x.md'
        destino.parent.mkdir()
        origem.replace(destino)
        self.assertFalse(pdf_texto.caminho_relatorio(destino).exists())
        with patch.object(pdf_texto, 'preparar_pdf', side_effect=AssertionError):
            self.assertFalse(converter.verificar_markdown(destino, {'fonte': str(self.pdf)}, self.raiz))
        anterior = pdf_texto.sha256(destino)
        destino.write_text(destino.read_text() + ' limpo')
        self.assertTrue(pdf_texto.registrar_derivacao_markdown(destino, anterior, 'limpeza'))
        with patch.object(pdf_texto, 'preparar_pdf', side_effect=AssertionError):
            self.assertFalse(converter.verificar_markdown(destino, {'fonte': str(self.pdf)}, self.raiz))

    def test_links_de_imagem_validos_nas_duas_pastas(self):
        relativo = Path('assets') / 'obra' / 'imagem.png'
        with patch.object(converter, 'REPO_ROOT', self.raiz):
            destinos = [self.raiz / pasta / 'obra.md'
                        for pasta in ('textos-por-limpar', 'textos-limpos')]
            resultados = [converter.destino_asset_pdf(destino, relativo) for destino in destinos]
        self.assertEqual(resultados, [(self.raiz / relativo, Path('..') / relativo)] * 2)

    def test_validacao_cobertura_invalida_ao_mudar_markdown_ou_pdf(self):
        criar_pdf(self.pdf, MAPA)
        md = self.raiz / 'x.md'
        md.write_text('Texto recuperado e auditado')
        meta = {'fonte': str(self.pdf)}
        for mudar_pdf in (False, True):
            pdf_texto.registrar_verificacao(md, {
                'versao': pdf_texto.VERSAO, 'status': 'validado-cobertura',
                'pdf_sha256': pdf_texto.sha256(self.pdf),
            })
            with patch.object(pdf_texto, 'preparar_pdf', side_effect=pdf_texto.PDFInseguro('revalidar')) as preparar:
                self.assertFalse(converter.verificar_markdown(md, meta, self.raiz))
                preparar.assert_not_called()
                if mudar_pdf:
                    criar_pdf(self.pdf, {**MAPA, chr(1): '\u00a0'})
                else:
                    md.write_text('Texto alterado')
                with self.assertRaisesRegex(pdf_texto.PDFInseguro, 'revalidar'):
                    converter.verificar_markdown(md, meta, self.raiz)

    def test_revisao_externa_aceita_pdf_sem_texto_e_invalida_ao_mudar_arquivos(self):
        criar_pdf(self.pdf, MAPA, texto=False)
        md = self.raiz / 'x.md'
        md.write_text('Texto extraido pelo Gemini e conferido pelo usuario')
        meta = {'fonte': str(self.pdf)}
        original = md.read_bytes()
        pdf_texto.registrar_revisao_externa(md, meta, self.raiz, 'Gemini')
        with patch.object(pdf_texto, 'preparar_pdf', side_effect=AssertionError):
            self.assertFalse(converter.verificar_markdown(md, meta, self.raiz))
        self.assertEqual(md.read_bytes(), original)
        md.write_text('Texto alterado')
        with self.assertRaises(pdf_texto.PDFRequerOCR):
            converter.verificar_markdown(md, meta, self.raiz)
        md.write_bytes(original)
        criar_pdf(self.pdf, MAPA)
        with patch.object(pdf_texto, 'preparar_pdf', side_effect=pdf_texto.PDFInseguro('PDF alterado')):
            with self.assertRaisesRegex(pdf_texto.PDFInseguro, 'PDF alterado'):
                converter.verificar_markdown(md, meta, self.raiz)

    def test_markdown_sem_pdf_nao_exige_dependencias(self):
        md = self.raiz / 'autoral.md'
        with patch.object(pdf_texto, 'dependencias', side_effect=AssertionError):
            self.assertFalse(converter.verificar_markdown(md, {}, self.raiz))

    def test_origem_ambigua_ou_declarada_ausente_bloqueia(self):
        with self.assertRaises(pdf_texto.PDFInseguro):
            pdf_texto.localizar_pdf(self.raiz/'x.md', {'fonte': 'sumiu.pdf'}, self.raiz)
        for pasta in ['PDF/a', 'PDF/b']:
            (self.raiz/pasta).mkdir(parents=True)
            (self.raiz/pasta/'x.pdf').touch()
        with self.assertRaises(pdf_texto.PDFInseguro):
            pdf_texto.localizar_pdf(self.raiz/'x.md', {}, self.raiz)

    def test_origem_com_unicode_equivalente_no_filesystem(self):
        raiz = self.raiz / 'Acadêmicos'
        raiz.mkdir()
        equivalente = Path(unicodedata.normalize('NFD', str(raiz)))
        if not equivalente.exists() or not equivalente.samefile(raiz):
            self.skipTest('Filesystem distingue representacoes Unicode')
        pdf = equivalente / 'fonte.pdf'
        pdf.touch()
        localizado = pdf_texto.localizar_pdf(raiz/'x.md', {'fonte': str(pdf)}, raiz)
        self.assertTrue(localizado.samefile(pdf))

    def test_origem_externa_e_symlink_para_fora_continuam_bloqueados(self):
        raiz = self.raiz / 'biblioteca'
        raiz.mkdir()
        fora = self.raiz / 'biblioteca-outra'
        fora.mkdir()
        pdf = fora / 'fonte.pdf'
        pdf.touch()
        link = raiz / 'atalho.pdf'
        link.symlink_to(pdf)
        for fonte in (pdf, link):
            with self.subTest(fonte=fonte), self.assertRaises(pdf_texto.PDFInseguro):
                pdf_texto.localizar_pdf(raiz/'x.md', {'fonte': str(fonte)}, raiz)

    def test_falha_docling_preserva_markdown(self):
        criar_pdf(self.pdf, {**MAPA, chr(2): ' '})
        md = self.raiz/'x.md'
        md.write_text('Original preservado')
        args = SimpleNamespace(forcar=True)
        with patch.object(converter, '_converter_docling', return_value=('fail', 'erro simulado')):
            status, _ = converter.converter_pdf(self.pdf, md, args)
        self.assertEqual(status, 'fail')
        self.assertEqual(md.read_text(), 'Original preservado')
        self.assertFalse(pdf_texto.caminho_relatorio(md).exists())

    def test_cobertura_rejeita_pagina_ausente(self):
        criar_pdf(self.pdf, MAPA)
        with self.assertRaises(pdf_texto.PDFInseguro):
            converter.validar_cobertura(self.pdf, {'pages': {}, 'texts': []})

    def test_cobertura_ignora_linha_editorial_de_producao(self):
        escritor = PdfWriter()
        pagina = escritor.add_blank_page(300, 300)
        pagina[NameObject('/Resources')] = objeto()
        pagina[NameObject('/Contents')] = escritor._add_object(stream(
            b"BT /F1 10 Tf (SKILLED VISIONS) Tj ET\n"
            b"BT /F1 8 Tf (GRASSENI-Pi-226.qxd 12/19/06 5:18 PM Page i) Tj ET"
        ))
        escritor.write(self.pdf)
        documento = {'pages': {'1': {}}, 'texts': [
            {'text': 'SKILLED VISIONS', 'prov': [{'page_no': 1}]}
        ]}
        converter.validar_cobertura(self.pdf, documento)

    def test_ocr_rejeita_pagina_sem_texto_mesmo_com_outra_pagina_extraida(self):
        criar_pdf(self.pdf, MAPA)
        leitor = PdfReader(self.pdf)
        escritor = PdfWriter()
        escritor.add_page(leitor.pages[0])
        escritor.add_page(leitor.pages[0])
        escritor.write(self.pdf)
        documento = {'pages': {'1': {}, '2': {}}, 'texts': [
            {'text': 'ABé', 'prov': [{'page_no': 1}]}]}
        with self.assertRaisesRegex(pdf_texto.PDFInseguro, 'OCR da pagina 2'):
            converter.validar_cobertura(self.pdf, documento, ocr=True)

    def test_ocr_permite_corrigir_identidade_dos_caracteres(self):
        criar_pdf(self.pdf, MAPA)
        documento = {'pages': {'1': {}}, 'texts': [
            {'text': 'XYZ', 'prov': [{'page_no': 1}]}]}
        converter.validar_cobertura(self.pdf, documento, ocr=True)

    def test_ocr_rejeita_pagina_reduzida_a_um_rotulo(self):
        criar_pdf(self.pdf, MAPA)
        leitor = PdfReader(self.pdf)
        escritor = PdfWriter()
        pagina = escritor.add_page(leitor.pages[0])
        linhas = [b'BT /F1 10 Tf 20 ' + str(y).encode() +
                  b' Td <' + b'0002' * 20 + b'> Tj ET'
                  for y in range(20, 200, 20)]
        pagina[NameObject('/Contents')] = escritor._add_object(stream(b'\n'.join(linhas)))
        escritor.write(self.pdf)
        documento = {'pages': {'1': {}}, 'texts': [
            {'text': 'Figura', 'prov': [{'page_no': 1}]}]}
        with self.assertRaisesRegex(pdf_texto.PDFInseguro, 'OCR da pagina 1'):
            converter.validar_cobertura(self.pdf, documento, ocr=True)

    def test_publicacao_preserva_metadados_e_imagem(self):
        criar_pdf(self.pdf, MAPA)
        md = self.raiz/'x.md'
        md.write_text('---\nauthor: Pessoa\n---\n\nTexto antigo')
        original = md.read_bytes()
        def gerar(pdf, candidato, args):
            pasta = candidato.parent/'imagens do artigo'
            pasta.mkdir()
            imagem = pasta/'figura.png'
            imagem.write_bytes(b'figura-teste')
            candidato.write_text(f'# Texto\n\nAB\u00e9\n\n![Imagem]({imagem.as_uri().removeprefix("file://")})')
            estrutura = candidato.parent/'doc.json'
            estrutura.write_text(json.dumps({'pages': {'1': {}}, 'texts': [
                {'text': 'AB\u00e9', 'prov': [{'page_no': 1}]}]}))
            converter.publicar_evidencia(candidato, estrutura)
            return 'ok', ''
        with patch.object(converter, '_converter_docling', side_effect=gerar):
            status, detalhe = converter.converter_pdf(self.pdf, md, SimpleNamespace(forcar=True))
        self.assertEqual(status, 'ok', detalhe)
        self.assertIn('author: Pessoa', md.read_text())
        self.assertNotIn('.conversao-', md.read_text())
        rel = json.loads(pdf_texto.caminho_relatorio(md).read_text())
        self.assertEqual(rel['md_sha256'], pdf_texto.sha256(md))
        self.assertEqual(next((self.raiz/'.docling-current/antes-recuperacao').glob('*.bak')).read_bytes(), original)

    def test_roer_bloqueia_antes_de_sqlite_ou_modelos(self):
        md = self.raiz/'x.md'
        md.write_text('# Teste\n\nTexto')
        with patch.object(roer, 'localizar_pdf', side_effect=pdf_texto.PDFInseguro('ambiguo')), \
             patch.object(roer, '_fonte_catalogada') as sqlite, \
             patch.object(roer, 'resumir_chunk') as leitura:
            r = roer.processar_documento(md, self.raiz/'fichas', self.raiz/'leituras', 'modelo')
        self.assertIn('ERRO', r['status'])
        sqlite.assert_not_called()
        leitura.assert_not_called()

    def test_fichar_preserva_leitura_sem_hash_apos_recuperacao(self):
        md = self.raiz/'x.md'
        md.write_text('# Teste\n\nTexto recuperado para leitura.')
        pasta = self.raiz/'leituras'
        pasta.mkdir()
        leitura = pasta/'LEITURA_x.md'
        leitura.write_text('Leitura antiga truncada')
        pdf_texto.registrar_verificacao(md, {'status': 'recuperado'})
        with patch.object(roer, 'verificar_markdown', return_value=False), \
             patch.object(roer, 'carregar_leitura_bruta_processada', side_effect=AssertionError('leitura antiga')), \
             patch.object(roer, 'resumir_chunk', return_value=(LEITURA_VALIDA, ['ensaio'])) as resumir, \
             patch.object(roer, 'consolidar_resumos', return_value=('Ficha nova', [])):
            r = roer.processar_documento(md, self.raiz/'fichas', pasta, 'modelo',
                                        modo='fichar', indexar_sqlite=False)
        self.assertEqual(r['estado_integridade'], 'incompleto')
        self.assertIn('Atualidade indeterminada', r['causa'])
        resumir.assert_not_called()
        self.assertEqual(leitura.read_text(), 'Leitura antiga truncada')
        self.assertFalse((self.raiz/'fichas/FICHA_x.md').exists())

    def test_falha_ao_preparar_auxiliares_preserva_markdown(self):
        criar_pdf(self.pdf, MAPA)
        md = self.raiz/'x.md'
        md.write_text('Original preservado')
        def gerar(pdf, candidato, args):
            candidato.write_text('AB\u00e9')
            estrutura = candidato.parent/'doc.json'
            estrutura.write_text(json.dumps({'pages': {'1': {}}, 'texts': [
                {'text': 'AB\u00e9', 'prov': [{'page_no': 1}]}]}))
            converter.publicar_evidencia(candidato, estrutura)
            return 'ok', ''
        with patch.object(converter, '_converter_docling', side_effect=gerar), \
             patch.object(converter, 'registrar_verificacao', side_effect=OSError('disco cheio')):
            status, _ = converter.converter_pdf(self.pdf, md, SimpleNamespace(forcar=True))
        self.assertEqual(status, 'fail')
        self.assertEqual(md.read_text(), 'Original preservado')

    def test_ocr_explicito_continua_disponivel(self):
        criar_pdf(self.pdf, MAPA, texto=False)
        md = self.raiz/'x.md'
        def gerar(pdf, candidato, args):
            self.assertTrue(args.forcar_ocr)
            candidato.write_text('Texto recuperado por OCR')
            estrutura = candidato.parent/'doc.json'
            estrutura.write_text(json.dumps({'pages': {'1': {}}, 'texts': [
                {'text': 'Texto recuperado por OCR', 'prov': [{'page_no': 1}]}]}))
            converter.publicar_evidencia(candidato, estrutura)
            return 'ok', ''
        with patch.object(converter, '_converter_docling', side_effect=gerar):
            status, detalhe = converter.converter_pdf(self.pdf, md, SimpleNamespace(forcar=True, com_ocr=True))
        self.assertEqual(status, 'ok', detalhe)
        self.assertEqual(json.loads(pdf_texto.caminho_relatorio(md).read_text())['status'], 'ocr')

    def test_busca_automatica_rejeita_symlink_externo_e_preserva_pdf_legitimo(self):
        import os
        (self.raiz / 'fontes' / 'PDF').mkdir(parents=True, exist_ok=True)
        externo = self.raiz.parent / 'externo.pdf'
        externo.write_bytes(b'%PDF-1.4\n')
        link = self.raiz / 'fontes' / 'PDF' / 'alvo.pdf'
        os.symlink(externo, link)
        md = self.raiz / 'alvo.md'
        md.write_text('# Alvo\n')
        with self.assertRaises(pdf_texto.PDFInseguro):
            pdf_texto.localizar_pdf(md, {}, self.raiz)

        link.unlink()
        legitimo = self.raiz / 'fontes' / 'PDF' / 'alvo.pdf'
        legitimo.write_bytes(b'%PDF-1.4\n')
        achado = pdf_texto.localizar_pdf(md, {}, self.raiz)
        self.assertIsNotNone(achado)
        self.assertEqual(achado.resolve(), legitimo.resolve())


if __name__ == '__main__':
    unittest.main()
