"""Infraestrutura linguística mínima (PT/EN) da interface pública do O Rato.

Utiliza apenas a biblioteca padrão do Python. Controla exclusivamente textos de
interface (menus, ajuda CLI e mensagens de terminal), preservando prompts,
contratos JSON, assinaturas, estados internos e metodologia interpretativa.
"""

from __future__ import annotations

import argparse
import os
from typing import Optional

IDIOMAS_SUPORTADOS = ("en", "pt")
IDIOMA_PADRAO = "en"
VAR_AMBIENTE_IDIOMA = "RATO_IDIOMA"

_idioma_ativo: Optional[str] = None

MENSAGENS: dict[str, dict[str, str]] = {
    # Geral / entrada
    "comum.padrao": {"en": "default", "pt": "padrão"},
    "comum.sim": {"en": "yes", "pt": "sim"},
    "comum.nao": {"en": "no", "pt": "não"},
    "comum.escolha": {"en": "Choice", "pt": "Escolha"},
    "comum.opcao_desconhecida": {"en": "Unknown option.", "pt": "Opção desconhecida."},
    "comum.numero": {"en": "Number", "pt": "Número"},
    "comum.numero_ou_opcao": {"en": "Number or option", "pt": "Número ou opção"},
    "comum.inicial_ou_opcao": {"en": "Initial or option", "pt": "Inicial ou opção"},
    "comum.numero_invalido": {"en": "Invalid number.", "pt": "Número inválido."},
    "comum.pasta_listar": {"en": "Folder to list", "pt": "Pasta para listar"},
    "comum.sem_compativeis": {
        "en": "No matching files found in this folder.",
        "pt": "Não encontrei arquivos compatíveis nessa pasta.",
    },
    "comum.setas_ajuda": {
        "en": "Arrows: move · Enter: select · q/Esc: cancel",
        "pt": "Setas: mover · Enter: escolher · q/Esc: cancelar",
    },
    "comum.executar_comando": {"en": "Run this command?", "pt": "Executar este comando?"},
    "comum.comando_cancelado": {"en": "Command cancelled.", "pt": "Comando cancelado."},
    "comum.pausar": {
        "en": "Press Enter to return to Toca...",
        "pt": "Pressione Enter para voltar à toca...",
    },
    # Cabeçalho e menu principal da Toca
    "toca.subtitulo": {
        "en": "Find. Interpret. Preserve. Question.",
        "pt": "biblioteca · rastros · toca",
    },
    "toca.menu.cacar.titulo": {"en": "CAÇAR", "pt": "CAÇAR"},
    "toca.menu.cacar.desc": {
        "en": "convert · clean · catalog",
        "pt": "converter · limpar · catalogar",
    },
    "toca.menu.roer.desc": {
        "en": "readings · embeddings · research notes",
        "pt": "leituras · embeddings · fichas",
    },
    "toca.menu.escavar.desc": {
        "en": "conditions of abstraction · experiments",
        "pt": "condições da abstração · experimentos",
    },
    "toca.menu.farejar.desc": {
        "en": "index · search · conceptualize · update",
        "pt": "indexar · buscar · conceituar · atualizar",
    },
    "toca.menu.digerir.desc": {
        "en": "tensions · questions · blind spots",
        "pt": "tensões · perguntas · pontos cegos",
    },
    "toca.menu.toca.desc": {
        "en": "library status",
        "pt": "estado da biblioteca",
    },
    "toca.menu.idioma.titulo": {"en": "LANGUAGE", "pt": "IDIOMA"},
    "toca.menu.idioma.desc": {
        "en": "interface: English / Português (current: {atual})",
        "pt": "interface: Português / English (atual: {atual})",
    },
    "toca.menu.sair": {"en": "EXIT", "pt": "SAIR"},
    "toca.menu.escolher_opcao": {"en": "Choose an option", "pt": "Escolha uma opção"},
    "toca.despedida": {
        "en": "O Rato returns to its burrow (toca).",
        "pt": "O rato volta para a toca.",
    },
    "toca.idioma.selecionar": {
        "en": "Interface language (prompts and internal schemas remain in Portuguese)",
        "pt": "Idioma da interface (prompts e esquemas internos permanecem em português)",
    },
    "toca.idioma.en": {"en": "English (default)", "pt": "English (padrão)"},
    "toca.idioma.pt": {"en": "Português", "pt": "Português"},
    "toca.idioma.alterado": {
        "en": "Interface language set to English.",
        "pt": "Idioma da interface definido para português.",
    },
    # Estado local (Toca)
    "toca.estado.titulo": {"en": "Local status", "pt": "Estado local"},
    "toca.estado.col_item": {"en": "Item", "pt": "Item"},
    "toca.estado.col_caminho": {"en": "Path", "pt": "Caminho"},
    "toca.estado.col_existe": {"en": "Exists?", "pt": "Existe?"},
    "toca.estado.raiz": {"en": "Project root: {raiz}", "pt": "Raiz do projeto: {raiz}"},
    # Buscas conceituais duplas
    "toca.busca_dupla.aviso": {
        "en": "Two independent searches will be executed.",
        "pt": "Serão executadas duas buscas independentes.",
    },
    "toca.busca_dupla.confirmar": {
        "en": "Run both searches?",
        "pt": "Executar ambas as buscas?",
    },
    "toca.busca_dupla.cancelada": {
        "en": "Searches cancelled.",
        "pt": "Buscas canceladas.",
    },
    "toca.busca_dupla.falhou": {
        "en": "Search {rotulo} failed (exit code {codigo}); the other search continues.",
        "pt": "A busca {rotulo} falhou (código {codigo}); a outra busca continua.",
    },
    "toca.busca_dupla.erro": {
        "en": "Search {rotulo} could not be executed: {exc}; the other search continues.",
        "pt": "A busca {rotulo} não pôde ser executada: {exc}; a outra busca continua.",
    },
    # Docling e seletores de arquivo
    "toca.docling.dispositivo": {
        "en": "Processing device",
        "pt": "Dispositivo de processamento",
    },
    "toca.docling.auto": {
        "en": "Automatic — uses the best available device",
        "pt": "Automático — usa o melhor dispositivo disponível",
    },
    "toca.docling.cpu": {
        "en": "CPU — forces processing on CPU",
        "pt": "CPU — força processamento no processador",
    },
    "toca.docling.timeout": {
        "en": "Maximum time per PDF, in seconds",
        "pt": "Tempo máximo por PDF, em segundos",
    },
    "toca.sel_md.sem_arquivos": {
        "en": "No .md files found in this folder.",
        "pt": "Não encontrei arquivos .md nessa pasta.",
    },
    "toca.sel_md.arquivo_especifico": {
        "en": "Specific file, leave empty for all",
        "pt": "Arquivo específico, vazio para todos",
    },
    "toca.sel_md.todos": {
        "en": "(process all Markdown files in the folder)",
        "pt": "(processar todos os Markdown da pasta)",
    },
    "toca.sel_md.titulo": {
        "en": "Choose the file for Roer",
        "pt": "Escolha o arquivo para roer",
    },
    "toca.sel_md.lista": {"en": "Markdown files", "pt": "Arquivos Markdown"},
    "toca.sel_md.numero": {"en": "File number", "pt": "Número do arquivo"},
    "toca.costuras.sem_grupos": {
        "en": "No groupable stitch files found in fichas/costuras.",
        "pt": "Não encontrei costuras agrupáveis em fichas/costuras.",
    },
    "toca.costuras.digitar": {
        "en": "Stitch files separated by spaces",
        "pt": "Arquivos de costura separados por espaço",
    },
    "toca.costuras.titulo": {
        "en": "Choose the stitch group",
        "pt": "Escolha o conjunto de costuras",
    },
    "toca.costuras.lista": {"en": "Stitch groups", "pt": "Conjuntos de costuras"},
    "toca.costuras.item": {
        "en": "{chave} ({qtd} stitch file(s))",
        "pt": "{chave} ({qtd} costura(s))",
    },
    # Menu CAÇAR
    "toca.cacar.desc": {
        "en": "Convert, clean, and catalog PDFs or Markdown.",
        "pt": "Converter, limpar e catalogar PDFs ou Markdown.",
    },
    "toca.cacar.etapa": {"en": "Stage", "pt": "Etapa"},
    "toca.cacar.op1": {
        "en": "Convert PDF/folder to Markdown",
        "pt": "Converter PDF/pasta em Markdown",
    },
    "toca.cacar.op2": {"en": "Clean Markdown", "pt": "Limpar Markdown"},
    "toca.cacar.op3": {
        "en": "Catalog Markdown/folder",
        "pt": "Catalogar Markdown/pasta",
    },
    "toca.cacar.op4": {
        "en": "Convert PDF and clean/catalog Markdown afterwards",
        "pt": "Converter PDF e limpar/catalogar o Markdown depois",
    },
    "toca.voltar": {"en": "Back to main menu", "pt": "Voltar ao menu principal"},
    "toca.cacar.escolher_pdf": {
        "en": "Choose PDF to convert",
        "pt": "Escolha PDF para converter",
    },
    "toca.cacar.todos_pdfs": {
        "en": "(process all PDFs in the folder)",
        "pt": "(processar todos os PDFs da pasta)",
    },
    "toca.cacar.pdf_manual": {"en": "PDF or PDF folder", "pt": "PDF ou pasta de PDFs"},
    "toca.cacar.pasta_saida": {"en": "Output folder", "pt": "Pasta de saída"},
    "toca.cacar.pasta_saida_md": {
        "en": "Markdown output folder",
        "pt": "Pasta de saída dos Markdown",
    },
    "toca.cacar.forcar_reconv": {
        "en": "Force reconversion if Markdown already exists?",
        "pt": "Forçar reconversão se o Markdown já existir?",
    },
    "toca.cacar.ocr": {"en": "Allow Docling OCR?", "pt": "Permitir OCR do Docling?"},
    "toca.cacar.limite_pdfs": {
        "en": "PDF limit, leave empty for all",
        "pt": "Limite de PDFs, vazio para todos",
    },
    "toca.cacar.escolher_md_limpar": {
        "en": "Choose Markdown to clean",
        "pt": "Escolha Markdown para limpar",
    },
    "toca.cacar.md_manual": {
        "en": "Markdown file or folder",
        "pt": "Arquivo Markdown ou pasta",
    },
    "toca.cacar.notas_rodape": {
        "en": "Convert footnotes to Markdown?",
        "pt": "Converter notas de rodapé para Markdown?",
    },
    "toca.cacar.duvidas_ocr": {
        "en": "Mark OCR doubts?",
        "pt": "Marcar dúvidas de OCR?",
    },
    "toca.cacar.catalogar_final": {
        "en": "Catalog at the end?",
        "pt": "Catalogar ao final?",
    },
    "toca.cacar.escolher_md_cat": {
        "en": "Choose Markdown to catalog",
        "pt": "Escolha Markdown para catalogar",
    },
    "toca.cacar.recursivo": {
        "en": "Search Markdown recursively?",
        "pt": "Procurar Markdown recursivamente?",
    },
    "toca.cacar.forcar_meta": {
        "en": "Force recalculation of existing metadata?",
        "pt": "Forçar recálculo de metadados existentes?",
    },
    "toca.cacar.limite_arquivos": {
        "en": "File limit, leave empty for all",
        "pt": "Limite de arquivos, vazio para todos",
    },
    "toca.cacar.md_alvo": {
        "en": "Markdown to clean/catalog: {alvo}",
        "pt": "Markdown para limpar/catalogar: {alvo}",
    },
    "toca.cacar.erro_conv": {
        "en": "Conversion incomplete or failed. Cleaning and cataloging were not started. Check rato/logs/conversao-docling.tsv.",
        "pt": "Conversão incompleta ou com erro. A limpeza e a catalogação não foram iniciadas. Consulte rato/logs/conversao-docling.tsv.",
    },
    # Menu ROER
    "toca.roer.modo": {"en": "Mode", "pt": "Modo"},
    "toca.roer.modo.completo": {
        "en": "Readings, embeddings, SQLite, and sheets",
        "pt": "Leituras, embeddings, SQLite e fichas",
    },
    "toca.roer.modo.indexar": {
        "en": "Embeddings and SQLite",
        "pt": "Embeddings e SQLite",
    },
    "toca.roer.modo.fichar": {
        "en": "Interpretive sheet",
        "pt": "Ficha interpretativa",
    },
    "toca.roer.modo.retomar": {
        "en": "Resume with mandatory cache",
        "pt": "Retomada com cache obrigatório",
    },
    "toca.roer.aviso_fichar": {
        "en": "Warning: fichar mode uses an existing raw reading in fichas/leituras-brutas/ and does not generate embeddings. If no reading exists yet, run indexar or completo first.",
        "pt": "Aviso: o modo fichar usa uma leitura bruta já existente em fichas/leituras-brutas/ e não gera embeddings. Se ainda não houver leitura, rode indexar ou completo primeiro.",
    },
    "toca.roer.aviso_indexar": {
        "en": "indexar mode creates/updates raw readings, SQLite, and embeddings, but does not generate a final sheet.",
        "pt": "O modo indexar gera/atualiza leituras brutas, SQLite e embeddings, mas não cria ficha final.",
    },
    "toca.roer.perfil": {
        "en": "Processing profile",
        "pt": "Perfil de processamento",
    },
    "toca.roer.perfil.openai": {
        "en": "Processing exclusively via OpenAI API",
        "pt": "Processamento exclusivamente pela API da OpenAI",
    },
    "toca.roer.perfil.ollama": {
        "en": "Processing exclusively local",
        "pt": "Processamento exclusivamente local",
    },
    "toca.roer.perfil.hibrido": {
        "en": "Choose the provider for each stage",
        "pt": "Escolher o provedor de cada etapa",
    },
    "toca.roer.pasta_md": {
        "en": "Folder with Markdown references",
        "pt": "Pasta com referências Markdown",
    },
    "toca.roer.pasta_fichas": {
        "en": "Sheets output folder",
        "pt": "Pasta de saída das fichas",
    },
    "toca.roer.emb_openai": {
        "en": "OpenAI embedding model",
        "pt": "Modelo OpenAI de embeddings",
    },
    "toca.roer.emb_local": {
        "en": "Local embedding model",
        "pt": "Modelo local de embeddings",
    },
    "toca.roer.prov_emb": {
        "en": "Embeddings provider",
        "pt": "Provedor dos embeddings",
    },
    "toca.roer.prov.openai": {"en": "OpenAI API", "pt": "API da OpenAI"},
    "toca.roer.prov.ollama": {"en": "Local Ollama", "pt": "Ollama local"},
    "toca.roer.modelo_emb": {"en": "Embedding model", "pt": "Modelo de embeddings"},
    "toca.roer.pasta_leituras": {
        "en": "Raw readings folder",
        "pt": "Pasta de leituras brutas",
    },
    "toca.roer.pasta_emb": {"en": "Embeddings folder", "pt": "Pasta de embeddings"},
    "toca.roer.sqlite": {"en": "SQLite database", "pt": "Banco SQLite"},
    "toca.roer.prov_leitura": {
        "en": "Raw readings provider",
        "pt": "Provedor das leituras brutas",
    },
    "toca.roer.mod_leitura_openai": {
        "en": "OpenAI model for reading",
        "pt": "Modelo OpenAI para leitura",
    },
    "toca.roer.mod_leitura_ollama": {
        "en": "Ollama model for reading (alternative: qwen3:8b)",
        "pt": "Modelo Ollama para leitura (alternativa: qwen3:8b)",
    },
    "toca.roer.prov_ficha": {
        "en": "Final sheet provider",
        "pt": "Provedor da ficha final",
    },
    "toca.roer.mod_ficha_openai": {
        "en": "OpenAI model for final sheet",
        "pt": "Modelo OpenAI para ficha",
    },
    "toca.roer.mod_ficha_ollama": {
        "en": "Ollama model for consolidation/sheet (alternative: qwen3:14b)",
        "pt": "Modelo Ollama de consolidação/ficha (alternativa: qwen3:14b)",
    },
    "toca.roer.retomar_unico": {
        "en": "Select a single file to resume.",
        "pt": "Selecione um único arquivo para retomar.",
    },
    "toca.roer.retomar_de": {"en": "Resume from", "pt": "Retomar a partir de"},
    "toca.roer.retomar_ficha": {"en": "Final sheet", "pt": "Ficha final"},
    "toca.roer.retomar_r2": {"en": "Second round", "pt": "Segunda rodada"},
    "toca.roer.retomar_r3": {"en": "Third round", "pt": "Terceira rodada"},
    "toca.roer.subpastas": {
        "en": "Search Markdown in subfolders too?",
        "pt": "Buscar Markdown também em subpastas?",
    },
    "toca.roer.filtro_int": {
        "en": "Markdown integrity filter",
        "pt": "Filtro de integridade dos Markdown",
    },
    "toca.roer.filtro_bons": {
        "en": "Only bom-para-roer",
        "pt": "Apenas bom-para-roer",
    },
    "toca.roer.filtro_ressalvas": {
        "en": "bom-para-roer + aceitavel-com-ressalvas",
        "pt": "Bom-para-roer + aceitavel-com-ressalvas",
    },
    "toca.roer.filtro_todos": {
        "en": "All Markdown files found",
        "pt": "Todos os Markdown encontrados",
    },
    "toca.roer.dry_run": {
        "en": "Only list the batch without processing?",
        "pt": "Apenas listar o lote, sem processar?",
    },
    "toca.roer.forcar": {
        "en": "Reprocess existing sheets?",
        "pt": "Reprocessar fichas existentes?",
    },
    "toca.roer.codigo1": {
        "en": "Roer finished with incomplete work or items requiring review.",
        "pt": "Roer terminou com trabalho incompleto ou pendente de revisão.",
    },
    "toca.roer.codigo2": {
        "en": "Roer did not start: check the input or prerequisites.",
        "pt": "Roer não iniciou: verifique a entrada ou os pré-requisitos.",
    },
    "toca.roer.interrompido": {
        "en": "Roer interrupted (exit code {codigo}).",
        "pt": "Roer interrompido (código {codigo}).",
    },
    # Menu ESCAVAR
    "toca.escavar.desc": {
        "en": "Read conditions of abstraction from a raw reading.",
        "pt": "Ler condições da abstração a partir de uma leitura bruta.",
    },
    "toca.escavar.escolher": {
        "en": "Choose the raw reading to excavate",
        "pt": "Escolha a leitura bruta para escavar",
    },
    "toca.escavar.manual": {"en": "LEITURA_*.md file", "pt": "Arquivo LEITURA_*.md"},
    "toca.escavar.provedor": {"en": "Provider", "pt": "Provedor"},
    "toca.escavar.saida": {
        "en": "Excavations output folder",
        "pt": "Pasta de saída das escavações",
    },
    "toca.escavar.mod_openai": {"en": "OpenAI model", "pt": "Modelo OpenAI"},
    "toca.escavar.mod_ollama": {"en": "Ollama model", "pt": "Modelo Ollama"},
    "toca.escavar.forcar": {
        "en": "Overwrite existing excavation?",
        "pt": "Sobrescrever escavação existente?",
    },
    # Menu FAREJAR
    "toca.farejar.acao": {"en": "Action", "pt": "Ação"},
    "toca.farejar.op1": {"en": "Index library", "pt": "Indexar biblioteca"},
    "toca.farejar.op2": {"en": "Search traces", "pt": "Buscar rastros"},
    "toca.farejar.op3": {
        "en": "Generate conceptual sheet",
        "pt": "Gerar ficha conceitual",
    },
    "toca.farejar.op4": {
        "en": "Update conceptual sheets",
        "pt": "Atualizar fichas conceituais",
    },
    "toca.farejar.op5": {"en": "Record learning", "pt": "Registrar aprendizado"},
    "toca.farejar.op6": {"en": "List learnings", "pt": "Listar aprendizados"},
    "toca.farejar.pasta_md": {
        "en": "Folder with Markdown",
        "pt": "Pasta com Markdown",
    },
    "toca.farejar.aviso_indexar": {
        "en": "This step updates only SQLite textual search. Provider/model-specific embeddings are generated by ROER.",
        "pt": "Esta etapa atualiza apenas a busca textual SQLite. Os embeddings separados por provedor/modelo são gerados pelo ROER.",
    },
    "toca.farejar.consulta": {"en": "Query", "pt": "Consulta"},
    "toca.farejar.tipo_busca": {"en": "Search type", "pt": "Tipo de busca"},
    "toca.farejar.busca.conceitual": {"en": "Embeddings", "pt": "Embeddings"},
    "toca.farejar.busca.palavras": {"en": "Text/FTS", "pt": "Texto/FTS"},
    "toca.farejar.busca.hibrida": {
        "en": "Embeddings + text",
        "pt": "Embeddings + texto",
    },
    "toca.farejar.perfil_emb": {
        "en": "Embeddings profile",
        "pt": "Perfil de embeddings",
    },
    "toca.farejar.emb_ollama": {"en": "Local embeddings", "pt": "Embeddings locais"},
    "toca.farejar.emb_openai": {
        "en": "Embeddings via OpenAI API",
        "pt": "Embeddings pela API da OpenAI",
    },
    "toca.farejar.emb_ambos": {
        "en": "Run the same query in both spaces, without fusion",
        "pt": "Executar a mesma consulta nos dois espaços, sem fusão",
    },
    "toca.farejar.mod_bge": {
        "en": "Local model for BGE search",
        "pt": "Modelo local para a busca BGE",
    },
    "toca.farejar.mod_openai_busca": {
        "en": "OpenAI model for OpenAI search",
        "pt": "Modelo OpenAI para a busca OpenAI",
    },
    "toca.farejar.perfil_hibrido": {
        "en": "Local embeddings and writing via OpenAI API",
        "pt": "Embeddings locais e escrita pela API da OpenAI",
    },
    "toca.farejar.perfil_manual": {
        "en": "Choose the provider for each stage",
        "pt": "Escolher o provedor de cada etapa",
    },
    "toca.farejar.prov_chat": {
        "en": "Conceptual sheet provider",
        "pt": "Provedor da ficha conceitual",
    },
    "toca.farejar.prov_relacoes": {
        "en": "Relations provider",
        "pt": "Provedor das relações",
    },
    "toca.farejar.mod_chat": {
        "en": "Model for conceptual sheet",
        "pt": "Modelo para ficha conceitual",
    },
    "toca.farejar.mod_relacoes": {
        "en": "Model to evaluate relations",
        "pt": "Modelo para avaliar relações",
    },
    "toca.farejar.pasta_conceitos": {
        "en": "Folder to save conceptual sheets",
        "pt": "Pasta para salvar fichas conceituais",
    },
    "toca.farejar.atualizacao": {"en": "Update mode", "pt": "Atualização"},
    "toca.farejar.at_todos": {
        "en": "Update all conceptual sheets",
        "pt": "Atualizar todas as fichas conceituais",
    },
    "toca.farejar.at_alguns": {
        "en": "Update specific concepts",
        "pt": "Atualizar conceitos específicos",
    },
    "toca.farejar.at_listar": {
        "en": "List existing concepts",
        "pt": "Listar conceitos existentes",
    },
    "toca.farejar.conceitos_pv": {
        "en": "Concepts separated by semicolons",
        "pt": "Conceitos separados por ponto e vírgula",
    },
    "toca.farejar.aprendizado": {
        "en": "Learning/correction",
        "pt": "Aprendizado/correção",
    },
    "toca.farejar.tags": {
        "en": "Tags separated by spaces",
        "pt": "Tags separadas por espaço",
    },
    # Menu DIGERIR
    "toca.digerir.op1": {"en": "Digest", "pt": "Digestão"},
    "toca.digerir.op2": {"en": "Stitch", "pt": "Costura"},
    "toca.digerir.op3": {"en": "Compare stitches", "pt": "Comparar costuras"},
    "toca.digerir.escolher_ficha": {
        "en": "Choose the sheet to stitch",
        "pt": "Escolha a ficha para costurar",
    },
    "toca.digerir.manual_ficha": {
        "en": "Markdown file to stitch",
        "pt": "Arquivo Markdown para costurar",
    },
    "toca.digerir.salvar_costura": {
        "en": "Save stitch in fichas/costuras?",
        "pt": "Salvar costura em fichas/costuras?",
    },
    "toca.digerir.selecao": {"en": "Selection", "pt": "Seleção"},
    "toca.digerir.sel_grupo": {
        "en": "Choose group by sheet name",
        "pt": "Escolher conjunto pelo nome da ficha",
    },
    "toca.digerir.sel_manual": {
        "en": "Enter files manually",
        "pt": "Digitar arquivos manualmente",
    },
    "toca.digerir.salvar_comp": {
        "en": "Save comparison in fichas/costuras?",
        "pt": "Salvar comparação em fichas/costuras?",
    },
    "toca.digerir.fonte": {"en": "Source", "pt": "Fonte"},
    "toca.digerir.fonte_chunks": {
        "en": "Recent chunks from database",
        "pt": "Chunks recentes do banco",
    },
    "toca.digerir.fonte_arquivos": {
        "en": "Selected Markdown files",
        "pt": "Arquivos Markdown escolhidos",
    },
    "toca.digerir.dias": {"en": "Lookback days", "pt": "Dias retroativos"},
    "toca.digerir.arquivos_md": {
        "en": "Markdown files separated by spaces",
        "pt": "Arquivos Markdown separados por espaço",
    },
    "toca.digerir.salvar_dig": {
        "en": "Save digest in fichas/digestoes?",
        "pt": "Salvar digestão em fichas/digestoes?",
    },
    # Ajuda CLI / wrapper
    "cli.arg_idioma": {
        "en": "Interface language (en or pt; default: en or RATO_IDIOMA)",
        "pt": "Idioma da interface (en ou pt; padrão: en ou RATO_IDIOMA)",
    },
    # escavar.py
    "escavar.cli.desc": {
        "en": "Generate conditions of abstraction exclusively from a raw reading of roer.py",
        "pt": "Gera condições da abstração exclusivamente a partir de uma leitura bruta do roer.py",
    },
    "escavar.cli.leitura": {
        "en": "Path to a LEITURA_*.md file",
        "pt": "Caminho para um arquivo LEITURA_*.md",
    },
    "escavar.cli.arquivo": {
        "en": "Original name or stem used only to locate LEITURA_*.md",
        "pt": "Nome original ou stem usado apenas para localizar LEITURA_*.md",
    },
    "escavar.cli.leituras": {
        "en": "Raw readings folder",
        "pt": "Pasta das leituras brutas",
    },
    "escavar.cli.saida": {"en": "Output folder", "pt": "Pasta de saída"},
    "escavar.cli.provedor": {
        "en": "Provider used to generate the excavation",
        "pt": "Provedor usado para gerar a escavação",
    },
    "escavar.cli.modelo": {
        "en": "Model used when --provedor is ollama",
        "pt": "Modelo usado quando --provedor ollama",
    },
    "escavar.cli.modelo_openai": {
        "en": "Model used when --provedor is openai",
        "pt": "Modelo usado quando --provedor openai",
    },
    "escavar.cli.forcar": {
        "en": "Overwrite existing excavation",
        "pt": "Sobrescreve escavação existente",
    },
    "escavar.msg.nao_encontrada": {
        "en": "❌ Raw reading not found: {caminho}",
        "pt": "❌ Leitura bruta não encontrada: {caminho}",
    },
    "escavar.msg.ja_existe": {
        "en": "⏭️  Excavation already exists: {caminho}",
        "pt": "⏭️  Escavação já existe: {caminho}",
    },
    "escavar.msg.chamando": {
        "en": "Calling {provedor}:{modelo}...",
        "pt": "Chamando {provedor}:{modelo}...",
    },
    "escavar.msg.interrompida": {
        "en": "Excavation interrupted: {erro}",
        "pt": "Escavação interrompida: {erro}",
    },
    "escavar.msg.salva": {
        "en": "✅ Excavation saved to: {caminho}",
        "pt": "✅ Escavação salva em: {caminho}",
    },
    # converter.py
    "converter.cli.desc": {
        "en": "Convert PDF(s) to Markdown using Docling",
        "pt": "Converte PDF(s) para Markdown com Docling",
    },
    "converter.cli.entrada": {"en": "PDF or folder with PDFs", "pt": "PDF ou pasta com PDFs"},
    "converter.cli.saida": {"en": "Output folder for .md files", "pt": "Pasta de saída dos .md"},
    "converter.cli.docling": {"en": "Path to the Docling binary", "pt": "Caminho do binário Docling"},
    "converter.cli.device": {
        "en": "Docling device (default: auto)",
        "pt": "Dispositivo Docling (padrão: auto)",
    },
    "converter.cli.com_ocr": {"en": "Enable Docling OCR", "pt": "Permite OCR do Docling"},
    "converter.cli.nao_recursivo": {
        "en": "Do not search PDFs in subfolders",
        "pt": "Não buscar PDFs em subpastas",
    },
    "converter.cli.forcar": {
        "en": "Reconvert even if .md already exists",
        "pt": "Reconverter mesmo se o .md já existir",
    },
    "converter.cli.limite": {"en": "Convert only N PDFs", "pt": "Converte só N PDFs"},
    "converter.cli.timeout": {
        "en": "Timeout per PDF in seconds",
        "pt": "Timeout por PDF em segundos",
    },
    "converter.err.timeout": {
        "en": "--timeout must be greater than zero",
        "pt": "--timeout deve ser maior que zero",
    },
    "converter.err.entrada": {
        "en": "input not found: {entrada}",
        "pt": "entrada não encontrada: {entrada}",
    },
    "converter.err.docling": {
        "en": "Docling not found: {docling}. Install Docling, set DOCLING_BIN, or pass --docling /path/to/docling.",
        "pt": "Docling não encontrado: {docling}. Instale o Docling, defina DOCLING_BIN ou use --docling /caminho/docling.",
    },
    "converter.msg.nenhum_pdf": {
        "en": "No PDFs found in: {entrada}",
        "pt": "Nenhum PDF encontrado em: {entrada}",
    },
    "converter.msg.encontrados": {
        "en": "{qtd} PDF(s) found",
        "pt": "{qtd} PDF(s) encontrado(s)",
    },
    "converter.msg.saida": {"en": "Output: {saida}", "pt": "Saída: {saida}"},
    "converter.msg.detalhe": {"en": "  Detail: {detalhe}", "pt": "  Detalhe: {detalhe}"},
    # catalogar.py
    "catalogar.cli.desc": {
        "en": "Generate or update bibliographic YAML frontmatter in Markdown files",
        "pt": "Gera ou atualiza YAML bibliográfico em Markdown",
    },
    "catalogar.cli.alvo": {"en": ".md file or folder", "pt": "Arquivo .md ou pasta"},
    "catalogar.cli.aplicar": {"en": "Write changes to disk", "pt": "Escreve as alterações"},
    "catalogar.cli.forcar": {
        "en": "Recalculate existing metadata",
        "pt": "Recalcula metadados existentes",
    },
    "catalogar.cli.recursivo": {
        "en": "Search .md files recursively",
        "pt": "Procura .md recursivamente",
    },
    "catalogar.cli.limite": {"en": "Process only N files", "pt": "Processa apenas N arquivos"},
    "catalogar.cli.sem_backup": {"en": "Do not create backups", "pt": "Não cria backup"},
    "catalogar.cli.autores": {
        "en": "Path to autores.yaml (default: next to script)",
        "pt": "Caminho para autores.yaml (padrão: junto ao script)",
    },
    "catalogar.msg.autores": {
        "en": "Authors loaded: {simples} single, {compostos} compound",
        "pt": "Autores carregados: {simples} simples, {compostos} compostos",
    },
    "catalogar.msg.nenhum": {
        "en": "No .md files found in: {alvo}",
        "pt": "Nenhum arquivo .md encontrado em: {alvo}",
    },
    "catalogar.msg.catalogado": {"en": "cataloged: {caminho}", "pt": "catalogado: {caminho}"},
    "catalogar.msg.atualizados": {
        "en": "\nUpdated files: {qtd}",
        "pt": "\nArquivos atualizados: {qtd}",
    },
    "catalogar.msg.backups": {"en": "Backups in: {pasta}", "pt": "Backups em: {pasta}"},
    "catalogar.msg.previa": {
        "en": "\nPreview: {qtd} file(s) with potential changes. Use --aplicar to write.",
        "pt": "\nPrévia: {qtd} arquivo(s) com alterações possíveis. Use --aplicar para escrever.",
    },
    # digerir.py
    "digerir.cli.arquivos": {
        "en": "Paths to .md files (Conscious Friction mode)",
        "pt": "Caminhos de arquivos .md (Modo Fricção Consciente)",
    },
    "digerir.cli.dias": {
        "en": "Lookback days to search (default: 30)",
        "pt": "Dias retroativos para buscar (padrão: 30)",
    },
    "digerir.cli.salvar": {
        "en": "Save output in fichas/digestoes/ or fichas/costuras/",
        "pt": "Salvar resultado em fichas/digestoes/ ou fichas/costuras/",
    },
    "digerir.cli.provedor": {"en": "Model provider", "pt": "Provedor do modelo"},
    "digerir.cli.modelo": {
        "en": "Model; defaults to provider default",
        "pt": "Modelo; padrão conforme o provedor",
    },
    "digerir.cli.tipo_texto": {
        "en": "Text type used in --modo costura (default: referencia)",
        "pt": "Tipo de texto usado em --modo costura (padrão: referencia)",
    },
    "digerir.cli.timeout": {
        "en": "Maximum time per Ollama call, in seconds (default: {padrao})",
        "pt": "Tempo máximo por chamada ao Ollama, em segundos (padrão: {padrao})",
    },
    "digerir.err.timeout": {
        "en": "--timeout-ollama must be greater than zero",
        "pt": "--timeout-ollama deve ser maior que zero",
    },
    "digerir.err.comparar": {
        "en": "--modo comparar-costuras requires --arquivos",
        "pt": "--modo comparar-costuras exige --arquivos",
    },
    "digerir.msg.modo_comparar": {
        "en": "🧵 O Rato in Compare Stitches mode...",
        "pt": "🧵 Rato em Modo Comparar Costuras...",
    },
    "digerir.msg.modo_costura": {
        "en": "🧵 O Rato in Stitch mode...",
        "pt": "🧵 Rato em Modo Costura...",
    },
    "digerir.msg.aviso_costura": {
        "en": "⚠ Warning: stitch mode works best with --arquivos",
        "pt": "⚠ Aviso: modo costura funciona melhor com --arquivos",
    },
    "digerir.msg.modo_digestao": {
        "en": "🐭 O Rato in Digest mode...",
        "pt": "🐭 Rato em Modo Digestão...",
    },
    "digerir.msg.comp_1": {
        "en": "   [1/3] Loading stitch files...",
        "pt": "   [1/3] Carregando costuras...",
    },
    "digerir.msg.comp_2": {
        "en": "   [2/3] Building interpretive comparison...",
        "pt": "   [2/3] Montando comparação interpretativa...",
    },
    "digerir.msg.comp_3": {
        "en": "   [3/3] Querying {provedor}:{modelo}...",
        "pt": "   [3/3] Consultando {provedor}:{modelo}...",
    },
    "digerir.msg.comp_salva": {
        "en": "\n✓ Stitch comparison saved to: {arquivo}",
        "pt": "\n✓ Comparação de costuras salva em: {arquivo}",
    },
    "digerir.msg.dig_1": {
        "en": "   [1/4] Mining persistent themes...",
        "pt": "   [1/4] Minerando temas persistentes...",
    },
    "digerir.msg.dig_2": {
        "en": "   [2/4] Gathering orphan questions...",
        "pt": "   [2/4] Colhendo perguntas órfãs...",
    },
    "digerir.msg.dig_3_arq": {
        "en": "   [3/4] Conscious Friction: loading files...",
        "pt": "   [3/4] Fricção Consciente: carregando arquivos...",
    },
    "digerir.msg.dig_3_ponto": {
        "en": "   [3/4] Blind Spot: extracting recent chunks...",
        "pt": "   [3/4] Ponto Cego: extraindo chunks recentes...",
    },
    "digerir.msg.dig_4": {
        "en": "   [4/4] Querying {provedor}:{modelo}...",
        "pt": "   [4/4] Consultando {provedor}:{modelo}...",
    },
    "digerir.msg.costura_salva": {
        "en": "\n✓ Stitch saved to: {arquivo}",
        "pt": "\n✓ Costura salva em: {arquivo}",
    },
    "digerir.msg.dig_salva": {
        "en": "\n✓ Digest saved to: {arquivo}",
        "pt": "\n✓ Digestão salva em: {arquivo}",
    },
    # limpar.py
    "limpar.cli.desc": {
        "en": "limpar.py — unified cleanup of PDF-extracted Markdown for the O Rato library",
        "pt": "limpar.py — limpeza unificada de Markdown extraído de PDF para a biblioteca do rato",
    },
    "limpar.cli.arquivo": {"en": ".md file to clean", "pt": "Ficheiro .md a limpar"},
    "limpar.cli.pasta": {
        "en": "Folder with .md files; default: {padrao}",
        "pt": "Pasta com ficheiros .md; padrão: {padrao}",
    },
    "limpar.cli.in_place": {
        "en": "Overwrite the original file",
        "pt": "Sobrescreve o ficheiro original",
    },
    "limpar.cli.saida": {
        "en": "Output file (only with arquivo)",
        "pt": "Ficheiro de saída (só com --arquivo)",
    },
    "limpar.cli.com_ollama": {
        "en": "Enable additional cleanup via Ollama",
        "pt": "Activa limpeza adicional via Ollama",
    },
    "limpar.cli.modelo_ollama": {
        "en": "Ollama model for cleanup",
        "pt": "Modelo Ollama para limpeza",
    },
    "limpar.cli.ollama_chars": {
        "en": "Maximum chunk size for Ollama",
        "pt": "Tamanho máximo de chunk para Ollama",
    },
    "limpar.cli.ollama_seletivo": {
        "en": "Send only suspect blocks to Ollama",
        "pt": "Envia só blocos suspeitos ao Ollama",
    },
    "limpar.cli.marcar_duvidas": {
        "en": "Mark suspect blocks with REVISAR OCR comment",
        "pt": "Marca blocos suspeitos com comentário REVISAR OCR",
    },
    "limpar.cli.diagnosticar": {
        "en": "Only classify Markdown quality; do not modify files",
        "pt": "Só classifica a qualidade dos Markdown; não altera arquivos",
    },
    "limpar.cli.atualizar_fm": {
        "en": "With --diagnosticar, write integridade-md to frontmatter",
        "pt": "Com --diagnosticar, grava integridade-md no frontmatter",
    },
    "limpar.cli.int_sem_backup": {
        "en": "With --atualizar-frontmatter, do not create Markdown backups",
        "pt": "Com --atualizar-frontmatter, não cria backup dos Markdown",
    },
    "limpar.cli.backup_int": {
        "en": "Backup folder for --atualizar-frontmatter",
        "pt": "Pasta de backups para --atualizar-frontmatter",
    },
    "limpar.cli.sem_int": {
        "en": "During normal cleanup, do not write integridade-md to frontmatter",
        "pt": "Na limpeza normal, não grava integridade-md no frontmatter",
    },
    "limpar.cli.relatorio": {
        "en": "CSV generated by --diagnosticar",
        "pt": "CSV gerado por --diagnosticar",
    },
    "limpar.cli.recursivo": {
        "en": "With --pasta, include non-ignored subfolders",
        "pt": "Com --pasta, inclui subpastas não ignoradas",
    },
    "limpar.cli.limite": {
        "en": "Process only N files (useful for testing)",
        "pt": "Processa só N ficheiros (útil para teste)",
    },
    "limpar.cli.converter_notas": {
        "en": "Convert loose footnotes to Markdown [^N] format",
        "pt": "Converte notas de rodapé soltas para formato Markdown [^N]",
    },
    "limpar.cli.catalogar": {
        "en": "After cleanup, add/update bibliographic frontmatter",
        "pt": "Depois da limpeza, adiciona/atualiza frontmatter bibliografico",
    },
    "limpar.cli.cat_forcar": {
        "en": "With --catalogar, recalculate existing metadata",
        "pt": "Com --catalogar, recalcula metadados existentes",
    },
    "limpar.cli.cat_sem_backup": {
        "en": "With --catalogar, do not create catalog backup",
        "pt": "Com --catalogar, nao cria backup da catalogacao",
    },
    "limpar.cli.autores": {
        "en": "With --catalogar, path to autores.yaml",
        "pt": "Com --catalogar, caminho para autores.yaml",
    },
    "limpar.cli.limpeza_pdf": {
        "en": "Compatibility: PDF structural cleanup is already part of the default pipeline",
        "pt": "Compatibilidade: a limpeza estrutural de PDF já faz parte do pipeline padrão",
    },
    "limpar.err.seletivo": {
        "en": "--ollama-seletivo requires --com-ollama",
        "pt": "--ollama-seletivo requer --com-ollama",
    },
    "limpar.err.saida_pasta": {
        "en": "--saida can only be used with a single file",
        "pt": "--saida só pode ser usado com --arquivo",
    },
    "limpar.err.diag_saida": {
        "en": "--diagnosticar does not use --saida",
        "pt": "--diagnosticar não usa --saida",
    },
    "limpar.err.fm_diag": {
        "en": "--atualizar-frontmatter requires --diagnosticar",
        "pt": "--atualizar-frontmatter requer --diagnosticar",
    },
    "limpar.msg.nenhum_md": {
        "en": "No .md files found in: {pasta}",
        "pt": "Nenhum .md encontrado em: {pasta}",
    },
    "limpar.msg.arq_nao_enc": {
        "en": "File not found: {arquivo}",
        "pt": "Ficheiro não encontrado: {arquivo}",
    },
    "limpar.msg.relatorio": {
        "en": "\nReport saved to: {caminho}",
        "pt": "\nRelatorio salvo em: {caminho}",
    },
    "limpar.msg.fm_atualizado": {
        "en": "Frontmatter updated with integridade-md.",
        "pt": "Frontmatter atualizado com integridade-md.",
    },
    "limpar.msg.encontrados": {
        "en": "📄 {qtd} file(s) found",
        "pt": "📄 {qtd} ficheiro(s) encontrado(s)",
    },
    "limpar.msg.cat_itens": {
        "en": " | cataloged: {itens}",
        "pt": " | catalogado: {itens}",
    },
    "limpar.msg.cat_sem": {
        "en": " | cataloged: no changes",
        "pt": " | catalogado: sem alterações",
    },
    # farejar.py
    "farejar.cli.desc": {
        "en": "Local memory and retrieval for academic references",
        "pt": "Memoria local para referencias academicas",
    },
    "farejar.cli.db": {
        "en": "SQLite library database file",
        "pt": "Arquivo SQLite da biblioteca",
    },
    "farejar.cli.env_file": {
        "en": "Optional local file with OPENAI_API_KEY",
        "pt": "Arquivo local opcional com OPENAI_API_KEY",
    },
    "farejar.cli.cmd_indexar": {
        "en": "Index Markdown files into SQLite FTS5",
        "pt": "Indexa arquivos Markdown",
    },
    "farejar.cli.pasta": {
        "en": "Folder with .md files",
        "pt": "Pasta com arquivos .md",
    },
    "farejar.cli.emb_modelo": {
        "en": "Ollama embedding model, e.g.: {padrao}",
        "pt": "Modelo de embedding Ollama, ex: {padrao}",
    },
    "farejar.cli.cmd_buscar": {
        "en": "Search traces without calling an LLM or saving a sheet",
        "pt": "Busca rastros sem chamar LLM nem salvar ficha",
    },
    "farejar.cli.cmd_conceituar": {
        "en": "Search traces and save a conceptual sheet",
        "pt": "Busca rastros e salva uma ficha conceitual",
    },
    "farejar.cli.cmd_farejar": {
        "en": "Compatibility alias: same as conceituar",
        "pt": "Compatibilidade: igual a conceituar",
    },
    "farejar.cli.somente_busca": {
        "en": "Compatibility: use the buscar subcommand",
        "pt": "Compatibilidade: use o comando buscar",
    },
    "farejar.cli.cmd_atualizar": {
        "en": "Regenerate existing conceptual sheets",
        "pt": "Regenera fichas conceituais existentes",
    },
    "farejar.cli.conceitos": {
        "en": "Specific concepts to update; empty updates all",
        "pt": "Conceitos especificos a atualizar; vazio atualiza todos",
    },
    "farejar.cli.pasta_conceitos": {
        "en": "Folder with CONCEITO_*.md files",
        "pt": "Pasta com CONCEITO_*.md",
    },
    "farejar.cli.listar": {
        "en": "List found concepts without regenerating sheets",
        "pt": "Lista conceitos encontrados sem regenerar fichas",
    },
    "farejar.cli.cmd_aprender": {
        "en": "Record a researcher correction or preference",
        "pt": "Registra uma correcao/preferencia sua",
    },
    "farejar.cli.cmd_aprendizados": {
        "en": "List recorded learnings",
        "pt": "Lista aprendizados registrados",
    },
    "farejar.cli.busca": {
        "en": "conceitual uses JSONL embeddings; palavras uses SQLite FTS; hibrida uses both",
        "pt": "conceitual usa embeddings JSONL; palavras usa SQLite FTS; hibrida usa ambos",
    },
    "farejar.cli.emb": {
        "en": "Embedding model for conceptual search",
        "pt": "Modelo de embedding Ollama para busca conceitual",
    },
    "farejar.cli.prov_emb": {
        "en": "Query embedding provider",
        "pt": "Provedor do embedding da consulta",
    },
    "farejar.cli.emb_dir": {
        "en": "Folder with .jsonl embedding files",
        "pt": "Pasta com arquivos .jsonl de embeddings",
    },
    "farejar.cli.agrupar": {
        "en": "Group display by work (obra), keeping manifestations separate",
        "pt": "Agrupa a apresentação por obra, mantendo as manifestações separadas",
    },
    "farejar.cli.prov_chat": {
        "en": "Provider used to generate the conceptual sheet",
        "pt": "Provedor usado para gerar a ficha conceitual",
    },
    "farejar.cli.mod_chat": {
        "en": "Model used to generate the conceptual sheet",
        "pt": "Modelo usado para gerar a ficha conceitual",
    },
    "farejar.cli.prov_rel": {
        "en": "Provider used to evaluate relations between traces",
        "pt": "Provedor usado para avaliar relacoes entre rastros",
    },
    "farejar.cli.mod_rel": {
        "en": "Model used to evaluate relations between traces",
        "pt": "Modelo usado para avaliar relacoes entre rastros",
    },
    "farejar.cli.pasta_saida": {
        "en": "Folder to save conceptual Markdown sheets",
        "pt": "Pasta para salvar fichas conceituais em Markdown",
    },
    "farejar.cli.max_chars_rel": {
        "en": "Maximum characters per trace in relation evaluation",
        "pt": "Maximo de caracteres por rastro na avaliacao de relacoes",
    },
    "farejar.cli.max_tok_hip": {
        "en": "Maximum output tokens for conceptual and exploratory sheet",
        "pt": "Maximo de tokens gerados na ficha conceitual e exploratoria",
    },
    "farejar.cli.max_tok_rel": {
        "en": "Maximum output tokens for relation evaluation layer",
        "pt": "Maximo de tokens gerados na camada de avaliacao de relacoes",
    },
    "farejar.msg.aprendizado_ok": {
        "en": "Learning recorded.",
        "pt": "Aprendizado registrado.",
    },
    # roer.py
    "roer.cli.desc": {
        "en": "Roer Markdown texts -> readings, embeddings, and research sheets",
        "pt": "Roer textos Markdown → leituras, embeddings e fichas Obsidian",
    },
    "roer.cli.pasta": {
        "en": "Folder with reference .md files",
        "pt": "Pasta com os .md de referências",
    },
    "roer.cli.saida": {
        "en": "Sheets output folder (required outside backfill)",
        "pt": "Pasta de saída das fichas (obrigatoria fora do backfill)",
    },
    "roer.cli.backfill_jsonl": {
        "en": "Append embeddings to a single existing JSONL without redoing readings",
        "pt": "Acrescenta embeddings a um unico JSONL existente, sem refazer leituras",
    },
    "roer.cli.backfill_lim": {
        "en": "Maximum new records in backfill (default: 5)",
        "pt": "Maximo de registros novos no backfill (padrao: 5)",
    },
    "roer.cli.backfill_lote": {
        "en": "Records per atomic checkpoint",
        "pt": "Registros por checkpoint atomico",
    },
    "roer.cli.backfill_dim": {
        "en": "Expected dimensions of the target model",
        "pt": "Dimensoes esperadas do modelo de destino",
    },
    "roer.cli.leituras": {
        "en": "Raw readings output folder",
        "pt": "Pasta de saída das leituras brutas",
    },
    "roer.cli.modelo": {"en": "Ollama model", "pt": "Modelo Ollama"},
    "roer.cli.prov_leitura": {
        "en": "Provider for generating raw readings",
        "pt": "Provedor para gerar leituras brutas",
    },
    "roer.cli.mod_openai": {
        "en": "OpenAI model for raw readings",
        "pt": "Modelo OpenAI para leituras brutas",
    },
    "roer.cli.env_file": {
        "en": "Optional local file with OPENAI_API_KEY",
        "pt": "Arquivo local opcional com OPENAI_API_KEY",
    },
    "roer.cli.prov_ficha": {
        "en": "Provider for generating the final sheet",
        "pt": "Provedor para gerar a ficha final",
    },
    "roer.cli.mod_ficha_openai": {
        "en": "OpenAI model for the final sheet",
        "pt": "Modelo OpenAI para a ficha final",
    },
    "roer.cli.mod_cons": {
        "en": "Optional Ollama model for intermediate syntheses and final sheet",
        "pt": "Modelo Ollama opcional para resumos intermediários e ficha final",
    },
    "roer.cli.mod_emb": {
        "en": "Model for batch embeddings",
        "pt": "Modelo Ollama para embeddings em lote",
    },
    "roer.cli.prov_emb": {"en": "Embeddings provider", "pt": "Provedor dos embeddings"},
    "roer.cli.embeddings": {
        "en": "JSONL embeddings output folder",
        "pt": "Pasta de saída dos embeddings JSONL",
    },
    "roer.cli.sqlite": {
        "en": "SQLite FTS database for textual chunk search",
        "pt": "Banco SQLite FTS para busca textual dos chunks originais",
    },
    "roer.cli.chunk_palavras": {
        "en": "Maximum number of words per chunk",
        "pt": "Número máximo de palavras por chunk",
    },
    "roer.cli.chunk_sobrep": {
        "en": "Overlap word count between chunks",
        "pt": "Número de palavras de sobreposição entre chunks",
    },
    "roer.cli.sem_emb": {
        "en": "Do not generate embeddings before consolidation",
        "pt": "Não gera embeddings antes da consolidação",
    },
    "roer.cli.sem_sqlite": {
        "en": "Do not index original chunks in SQLite textual search",
        "pt": "Não indexa chunks originais no SQLite de busca textual",
    },
    "roer.cli.modo": {
        "en": "Pipeline stage to execute",
        "pt": "Etapa do pipeline a executar",
    },
    "roer.cli.workers": {
        "en": "Documents in parallel (watch RAM usage)",
        "pt": "Documentos em paralelo (cuidado com RAM)",
    },
    "roer.cli.forcar": {
        "en": "Reprocess existing sheets",
        "pt": "Re-processa fichas já existentes",
    },
    "roer.cli.limite": {
        "en": "Process only N files (testing)",
        "pt": "Processa só N arquivos (teste)",
    },
    "roer.cli.arquivo": {
        "en": "Process a single file by name",
        "pt": "Processa um único arquivo pelo nome (ex: jackson-repair.md)",
    },
    "roer.cli.recursivo": {
        "en": "With --pasta, search Markdown in non-generated subfolders",
        "pt": "Com --pasta, busca Markdown em subpastas não geradas pelo Rato",
    },
    "roer.cli.dry_run": {
        "en": "List selected files and exit without processing",
        "pt": "Lista os arquivos selecionados e sai sem processar",
    },
    "roer.cli.integridade": {
        "en": "Process only files with matching integridade-md.status",
        "pt": "Processa só arquivos com integridade-md.status correspondente",
    },
    "roer.cli.orc_sint_openai": {
        "en": "Output limits per round; the last applies to subsequent rounds",
        "pt": "Limites por rodada; o último vale para as seguintes",
    },
    "roer.cli.retomar_rodada": {
        "en": "Require prior readings/rounds in legacy {orc} token cache",
        "pt": "Exige leituras e rodadas anteriores no cache histórico de {orc} tokens",
    },
    "roer.cli.orc_ficha_openai": {
        "en": "OpenAI output limit for the final sheet",
        "pt": "Limite de saída da ficha final pela OpenAI",
    },
    "roer.cli.retomar_ficha": {
        "en": "Require valid cache for all syntheses and readings in completo mode",
        "pt": "Exige cache válido para todas as sínteses e leituras do modo completo",
    },
    "roer.cli.orc_leitura_openai": {
        "en": "OpenAI output limit per partial reading",
        "pt": "Limite de saída por leitura parcial pela OpenAI",
    },
    "roer.cli.reutilizar_orc": {
        "en": "On resume, accept cache compatible with another OpenAI output limit",
        "pt": "Na retomada, aceita cache compatível com outro limite de saída OpenAI",
    },
    "roer.cli.think": {
        "en": "Ollama thinking mode for stage {etapa}",
        "pt": "Modo de raciocínio do Ollama na etapa {etapa}",
    },
    "roer.cli.somente_cache": {
        "en": "Abort if any partial reading lacks valid cache",
        "pt": "Interrompe se alguma leitura parcial não tiver cache válido",
    },
    "roer.cli.formato": {
        "en": "Generation format: auto by model/output, JSON, or legacy Markdown",
        "pt": "Formato automático por modelo e saída existente, JSON ou protocolo histórico",
    },
    "roer.cli.retomar_md_json": {
        "en": "In fichar mode, require valid cached textual readings and syntheses",
        "pt": "Em fichar, exige leituras e sínteses textuais válidas no cache",
    },
    "roer.cli.orc_sint_ollama": {
        "en": "Local JSON synthesis limits per round; the last applies to subsequent rounds",
        "pt": "Limites do fluxo JSON local por rodada; o último vale para as seguintes",
    },
    "roer.err.retomar_md_json": {
        "en": "--retomar-markdown-para-json requires modo fichar, --arquivo, and JSON format",
        "pt": "--retomar-markdown-para-json exige modo fichar, um arquivo e formato JSON",
    },
    "roer.err.orc_local": {
        "en": "Local synthesis budget must be positive",
        "pt": "O orçamento de síntese local deve ser positivo",
    },
    "roer.err.temp": {
        "en": "Sheet temperature must be between 0 and 2",
        "pt": "A temperatura da ficha deve estar entre 0 e 2",
    },
    "roer.err.think_leitura": {
        "en": "--think-leitura-ollama requires Ollama reading provider",
        "pt": "--think-leitura-ollama exige leitura pelo Ollama",
    },
    "roer.err.params_ollama": {
        "en": "Local synthesis and sheet parameters require Ollama",
        "pt": "Os parâmetros locais de síntese e ficha exigem Ollama",
    },
    "roer.err.orc_leitura": {
        "en": "Reading budget must be positive",
        "pt": "O orçamento de leitura deve ser positivo",
    },
    "roer.err.orc_ficha": {
        "en": "Final sheet budget must be positive",
        "pt": "O orçamento da ficha final deve ser positivo",
    },
    "roer.err.retomar_ficha": {
        "en": "Resuming final sheet only requires --modo completo and --arquivo",
        "pt": "A retomada apenas da ficha final exige --modo completo e --arquivo",
    },
    "roer.err.orc_sint": {
        "en": "Synthesis budget must be positive",
        "pt": "O orçamento de síntese deve ser positivo",
    },
    "roer.err.rodada_intervalo": {
        "en": "Resume round out of range",
        "pt": "Rodada de retomada fora do intervalo",
    },
    "roer.err.rodada_openai": {
        "en": "Round resume requires OpenAI sheet provider and a specific file",
        "pt": "A retomada por rodada exige ficha OpenAI e um arquivo específico",
    },
    "roer.err.backfill_dim": {
        "en": "backfill requires explicit --backfill-dimensoes and --modelo-embedding",
        "pt": "backfill exige --backfill-dimensoes e --modelo-embedding explicitos",
    },
}


def normalizar_idioma(valor: Optional[str]) -> str:
    """Normaliza um código de idioma para 'en' ou 'pt'."""
    if not valor or not isinstance(valor, str):
        raise ValueError(f"Idioma inválido: {valor!r}")
    limpo = valor.strip().lower().replace("_", "-")
    base = limpo.split("-", 1)[0]
    if base in IDIOMAS_SUPORTADOS:
        return base
    raise ValueError(f"Idioma não suportado: {valor!r}. Use 'en' ou 'pt'.")


def definir_idioma(valor: str) -> str:
    """Define o idioma ativo da sessão e propaga para RATO_IDIOMA."""
    global _idioma_ativo
    idioma = normalizar_idioma(valor)
    _idioma_ativo = idioma
    os.environ[VAR_AMBIENTE_IDIOMA] = idioma
    return idioma


def limpar_idioma_sessao() -> None:
    """Limpa o idioma em memória (útil em testes)."""
    global _idioma_ativo
    _idioma_ativo = None


def resolver_idioma(
    idioma_cli: Optional[str] = None,
    *,
    padrao: str = IDIOMA_PADRAO,
) -> str:
    """Resolve o idioma pela precedência: CLI > RATO_IDIOMA > sessão > padrão."""
    if idioma_cli is not None and str(idioma_cli).strip() != "":
        return normalizar_idioma(idioma_cli)
    env_val = os.environ.get(VAR_AMBIENTE_IDIOMA)
    if env_val and env_val.strip():
        try:
            return normalizar_idioma(env_val)
        except ValueError:
            return normalizar_idioma(padrao)
    if _idioma_ativo is not None:
        return _idioma_ativo
    return normalizar_idioma(padrao)


def obter_idioma() -> str:
    """Retorna o idioma efetivo atual."""
    return resolver_idioma()


def t(chave: str, *, idioma: Optional[str] = None, **kwargs: object) -> str:
    """Traduz uma chave de interface para o idioma ativo ou informado."""
    lang = normalizar_idioma(idioma) if idioma is not None else obter_idioma()
    entrada = MENSAGENS.get(chave)
    if entrada is None:
        return chave
    texto = entrada.get(lang) or entrada.get(IDIOMA_PADRAO) or chave
    if kwargs:
        return texto.format(**kwargs)
    return texto


def aplicar_idioma_cli(argv: Optional[list[str]] = None) -> str:
    """Pré-analisa --idioma antes do parser principal para localizar --help."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--idioma", choices=IDIOMAS_SUPORTADOS, default=None)
    ns, _ = pre.parse_known_args(argv)
    if ns.idioma:
        return definir_idioma(ns.idioma)
    return obter_idioma()


def adicionar_argumento_idioma(parser: argparse.ArgumentParser) -> None:
    """Adiciona a flag --idioma ao parser CLI preservando flags existentes."""
    parser.add_argument(
        "--idioma",
        choices=IDIOMAS_SUPORTADOS,
        default=None,
        help=t("cli.arg_idioma"),
    )
