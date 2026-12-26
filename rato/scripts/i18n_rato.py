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
        "en": "close reading · connections · interpretive sheets",
        "pt": "leitura imanente · relações · fichas",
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
    "toca.menu.arrumar.desc": {
        "en": "index originals and maintain search indexes",
        "pt": "indexar originais e manter os índices de busca",
    },
    "toca.arrumar.acao": {"en": "Arrumar action", "pt": "Operação do Arrumar"},
    "toca.arrumar.raiz": {"en": "Corpus root", "pt": "Raiz do corpus"},
    "toca.arrumar.db": {"en": "SQLite path", "pt": "Caminho do SQLite"},
    "toca.arrumar.documento": {"en": "Approved original Markdown", "pt": "Markdown original aprovado"},
    "toca.arrumar.armazenamento": {"en": "JSONL directory", "pt": "Diretório JSONL"},
    "toca.arrumar.limite": {"en": "Document tokens per segment", "pt": "Tokens por segmento documental"},
    "toca.roer.relacional": {"pt": "Incluir ou atualizar a leitura relacional com originais da biblioteca? A busca usa BGE-M3 local.", "en": "Include or refresh the relational reading using local BGE-M3 and original sources?"},
    "toca.roer.relacional_openai": {"pt": "Enviar excertos do original em estudo e passagens de outras obras à OpenAI para a análise relacional? Escolha Não para fazer essa etapa localmente com o Ollama.", "en": "Send excerpts from the original under study and passages from other works to OpenAI? Choose No to use local Ollama."},
    "toca.arrumar.estrutura": {"pt": "Reconhecer capítulos e autorias", "en": "Identify chapters and authors"},
    "toca.arrumar.gravar_estrutura": {
        "pt": "Gravar o mapa estrutural de {alvo}? Escolha Não para apenas visualizar.",
        "en": "Save the structural map for {alvo}? Choose No to preview only.",
    },
    "toca.arrumar.indexar": {"pt": "Indexar original · FTS5 + BGE-M3 local", "en": "Index original · FTS5 + local BGE-M3"},
    "toca.arrumar.selecionar": {"pt": "Selecione um original em textos-limpos", "en": "Select an original in textos-limpos"},
    "toca.arrumar.numero": {"pt": "Número do original (vazio para voltar)", "en": "Original number (blank to return)"},
    "toca.arrumar.confirmar_original": {"pt": "Indexar {arquivo} com FTS5 e BGE-M3 local?", "en": "Index {arquivo} with FTS5 and local BGE-M3?"},
    "toca.arrumar.roer_agora": {"pt": "FTS5 e BGE-M3 verificados · {arquivo}\nDeseja roer este documento agora?", "en": "FTS5 and BGE-M3 verified · {arquivo}\nRead this document with Roer now?"},
    "toca.arrumar.op1": {"en": "Diagnose source index", "pt": "Diagnosticar índice das fontes"},
    "toca.arrumar.op2": {"en": "Update source index", "pt": "Atualizar índice das fontes"},
    "toca.arrumar.op3": {"en": "Diagnose document vectors", "pt": "Diagnosticar vetores documentais"},
    "toca.arrumar.op4": {"en": "Vectorize an original with local BGE-M3", "pt": "Vetorizar original com BGE-M3 local"},
    "toca.arrumar.op7": {"en": "Review P6 invalidation pending", "pt": "Rever pendências de invalidação P6"},
    "toca.arrumar.sem_pendencias": {"en": "No withdrawn sources with P6 relations pending review.", "pt": "Nenhuma fonte retirada com relações P6 pendentes de revisão."},
    "toca.arrumar.selecionar_pendencia": {"en": "Select the source to review (number; blank to return)", "pt": "Selecione a fonte a rever (número; vazio para voltar)"},
    "toca.arrumar.selecionar_versao": {"en": "Select the text version", "pt": "Selecione a versão textual"},
    "toca.arrumar.confirmados": {"en": "Confirmed derivative relations:", "pt": "Derivações confirmadas:"},
    "toca.arrumar.ambiguos": {"en": "Ambiguous relations (not automatically included):", "pt": "Relações ambíguas (não incluídas automaticamente):"},
    "toca.arrumar.selecionar_legados": {"en": "Legacy products to include (numbers separated by spaces; blank for none)", "pt": "Produtos legados a incluir (números separados por espaços; vazio para nenhum)"},
    "toca.arrumar.selecionar_jsonl": {"en": "Ambiguous JSONL to include (numbers; blank for none)", "pt": "JSONL ambíguos a incluir (números; vazio para nenhum)"},
    "toca.arrumar.selecao_invalida": {"en": "Invalid selection.", "pt": "Seleção inválida."},
    "toca.arrumar.lista_exata": {"en": "Exact list proposed for deletion:", "pt": "Lista exata proposta para eliminação:"},
    "toca.arrumar.confirmacao_eliminar": {"en": "Type ELIMINAR to authorize exactly this list", "pt": "Digite ELIMINAR para autorizar exatamente esta lista"},
    "toca.arrumar.voltar": {"en": "Back", "pt": "Voltar"},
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
    # Menu CAÇAR
    "toca.cacar.desc": {
        "en": "Convert, diagnose, and catalog PDFs, EPUBs, or Markdown.",
        "pt": "Converter, diagnosticar e catalogar PDFs, EPUBs ou Markdown.",
    },
    "toca.cacar.etapa": {"en": "Stage", "pt": "Etapa"},
    "toca.cacar.op1": {
        "en": "Convert PDF/folder to Markdown",
        "pt": "Converter PDF/pasta em Markdown",
    },
    "toca.cacar.op2": {"en": "Diagnose Markdown (read only)", "pt": "Diagnosticar Markdown (somente leitura)"},
    "toca.cacar.op3": {
        "en": "Catalog Markdown/folder",
        "pt": "Catalogar Markdown/pasta",
    },
    "toca.cacar.op4": {
        "en": "Convert PDF and catalog Markdown afterwards",
        "pt": "Converter PDF e catalogar o Markdown depois",
    },
    "toca.cacar.op5": {"en": "Convert EPUB and catalog Markdown afterwards", "pt": "Converter EPUB e catalogar o Markdown depois"},
    "toca.cacar.op6": {"en": "Import Markdown as a new source for review", "pt": "Importar Markdown como nova fonte para revisão"},
    "toca.cacar.escolher_md_fonte": {"en": "Choose a Markdown file", "pt": "Escolha um Markdown para importar"},
    "toca.cacar.md_caminho": {"en": "Markdown file path", "pt": "Caminho do arquivo Markdown"},
    "toca.cacar.md_revisar": {
        "pt": "Cópia criada em {caminho}. Revise o texto, o título e a autoria. Para aprovar, mova a cópia para textos-limpos/ mantendo o doc_uid.",
        "en": "Copy created at {caminho}. Review the text, title and authorship. To approve, move the copy to textos-limpos/ and keep its doc_uid.",
    },
    "toca.cacar.escolher_epub": {"en": "Choose EPUB to convert", "pt": "Escolha EPUB para converter"},
    "toca.cacar.todos_epubs": {"en": "(process all EPUBs in the folder)", "pt": "(processar todos os EPUBs da pasta)"},
    "toca.cacar.epub_manual": {"en": "EPUB or EPUB folder", "pt": "EPUB ou pasta de EPUBs"},
    "toca.cacar.subpasta": {"en": "📁 {nome}/", "pt": "📁 {nome}/"},
    "toca.cacar.pasta_anterior": {"en": "../ (parent folder)", "pt": "../ (pasta anterior)"},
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
        "en": "Choose Markdown to diagnose",
        "pt": "Escolha Markdown para diagnosticar",
    },
    "toca.cacar.md_manual": {
        "en": "Markdown file or folder",
        "pt": "Arquivo Markdown ou pasta",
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
        "en": "Markdown to catalog: {alvo}",
        "pt": "Markdown para catalogar: {alvo}",
    },
    "toca.cacar.erro_conv": {
        "en": "Conversion incomplete or failed. Cataloging was not started. Check rato/logs/conversao-docling.tsv.",
        "pt": "Conversão incompleta ou com erro. A catalogação não foi iniciada. Consulte rato/logs/conversao-docling.tsv.",
    },
    # Menu ROER
    "toca.roer.comparar": {
        "pt": "Leitura ou ficha antiga sem hash. Preservar os arquivos e gerar uma versão de comparação em {pasta}, fora do índice? Escolha Não para cancelar.",
        "en": "Legacy reading or sheet without a hash. Preserve the files and generate a comparison version in {pasta} outside the index? Choose No to cancel.",
    },
    "toca.roer.modo": {"en": "Mode", "pt": "Modo"},
    "toca.roer.modo.completo": {
        "en": "Immanent and relational reading",
        "pt": "Leitura imanente e relacional",
    },
    "toca.roer.modo.imanente": {"pt": "Ler apenas o documento", "en": "Read the document alone"},
    "toca.roer.modo.relacional": {"pt": "Atualizar relações de uma ficha existente", "en": "Update relations in an existing sheet"},
    "toca.roer.modo.fichar": {
        "en": "Create a sheet from an existing reading",
        "pt": "Gerar ficha a partir de uma leitura existente",
    },
    "toca.roer.modo.retomar": {
        "en": "Resume processing or build a sheet from a raw reading",
        "pt": "Continuar processamento ou gerar ficha da leitura bruta",
    },
    "toca.roer.aviso_fichar": {
        "en": "This mode uses an existing raw reading. If none exists, choose completo first.",
        "pt": "Este modo usa uma leitura bruta existente. Se ainda não houver uma, escolha completo primeiro.",
    },
    "toca.roer.perfil.terra": {
        "pt": "Terra · comparar com leitura salva (Qwen ou Terra)",
        "en": "Terra · compare using a saved reading (Qwen or Terra)",
    },
    "toca.roer.terra_ausente": {
        "pt": "Nenhuma leitura compatível na biblioteca ou nas comparações. Nenhuma geração iniciada.",
        "en": "No matching library or comparison reading. No generation started.",
    },
    "toca.roer.biblioteca": {"pt": "Biblioteca", "en": "Library"},
    "toca.roer.terra_origem": {"pt": "Leitura de origem", "en": "Source reading"},
    "toca.roer.terra_completo": {
        "pt": "Enviar à API paga da OpenAI (Terra) as leituras de {arquivo} da versão {versao}, trechos originais e passagens de outras obras para síntese e relações? Nova versão em {destino}.",
        "en": "Send the readings of {arquivo} from {versao}, original excerpts and passages from other works to the paid OpenAI API (Terra) for synthesis and relations? New version in {destino}.",
    },
    "toca.roer.terra_imanente": {
        "pt": "Enviar à API paga da OpenAI (Terra) as leituras de {arquivo} da versão {versao} e trechos da própria obra para síntese? Nova versão em {destino}.",
        "en": "Send the readings of {arquivo} from {versao} and excerpts from that work to the paid OpenAI API (Terra) for synthesis? New version in {destino}.",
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
        "en": "Select a single file for this mode.",
        "pt": "Selecione um único arquivo para este modo.",
    },
    "toca.roer.retomar_de": {"en": "Resume from", "pt": "Retomar a partir de"},
    "toca.roer.retomar_ficha": {"en": "Resume final sheet from cache", "pt": "Retomar ficha final pelo cache"},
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
    "toca.roer.novo_teto": {
        "en": "{etapa} reached {atual} output tokens. New ceiling for this stage (paid retry)",
        "pt": "{etapa} atingiu {atual} tokens de saída. Novo teto apenas para esta etapa (nova chamada paga)",
    },
    "toca.roer.confirmar_retentativa": {
        "en": "Retry {etapa} with up to {novo} output tokens? This is an additional paid API call; earlier stages must come from cache.",
        "pt": "Repetir {etapa} com até {novo} tokens de saída? É uma chamada paga adicional; etapas anteriores devem vir do cache.",
    },
    "toca.roer.teto_invalido": {
        "en": "Enter an integer above {atual} and at most 32000; no retry was run.",
        "pt": "Indique um inteiro superior a {atual} e até 32000; nenhuma nova tentativa foi executada.",
    },
    "toca.roer.interrompido": {
        "en": "Roer interrupted (exit code {codigo}).",
        "pt": "Roer interrompido (código {codigo}).",
    },
    "toca.digerir.provedor": {"en": "Provider", "pt": "Provedor"},
    "toca.digerir.mod_openai": {"en": "OpenAI model", "pt": "Modelo OpenAI"},
    "toca.digerir.mod_ollama": {"en": "Ollama model", "pt": "Modelo Ollama"},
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
    "toca.farejar.op7": {"en": "Investigate · search, select and read notes", "pt": "Investigar · buscar, selecionar e ler fichas"},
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
    "toca.farejar.escala": {"en": "Search scale", "pt": "Escala de pesquisa"},
    "toca.farejar.passagens": {"en": "Passages", "pt": "Passagens"},
    "toca.farejar.documentos": {"en": "Distinct documents", "pt": "Documentos distintos"},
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
    "toca.farejar.mod_bge": {
        "en": "Local model for BGE search",
        "pt": "Modelo local para a busca BGE",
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
    "toca.digerir.temporal": {"en": "Explore a question over time · Terra", "pt": "Digerir uma questão no tempo · Terra"},
    "toca.digerir.percurso": {"en": "Research timeline", "pt": "Percurso da pesquisa"},
    "toca.digerir.op1": {"en": "Digest", "pt": "Digestão"},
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
        "en": "Save digest in fichas/digerir?",
        "pt": "Salvar digestão em fichas/digerir?",
    },
    # Ajuda CLI / wrapper
    "cli.arg_idioma": {
        "en": "Interface language (en or pt; default: en or RATO_IDIOMA)",
        "pt": "Idioma da interface (en ou pt; padrão: en ou RATO_IDIOMA)",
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
        "en": "Save output in fichas/digerir/",
        "pt": "Salvar resultado em fichas/digerir/",
    },
    "digerir.cli.provedor": {"en": "Model provider", "pt": "Provedor do modelo"},
    "digerir.cli.modelo": {
        "en": "Model; defaults to provider default",
        "pt": "Modelo; padrão conforme o provedor",
    },
    "digerir.cli.timeout": {
        "en": "Maximum time per Ollama call, in seconds (default: {padrao})",
        "pt": "Tempo máximo por chamada ao Ollama, em segundos (padrão: {padrao})",
    },
    "digerir.err.timeout": {
        "en": "--timeout-ollama must be greater than zero",
        "pt": "--timeout-ollama deve ser maior que zero",
    },
    "digerir.msg.modo_digestao": {
        "en": "🐭 O Rato in Digest mode...",
        "pt": "🐭 Rato em Modo Digestão...",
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
    "digerir.msg.dig_salva": {
        "en": "\n✓ Digest saved to: {arquivo}",
        "pt": "\n✓ Digestão salva em: {arquivo}",
    },
    # limpar.py
    "limpar.cli.desc": {
        "en": "limpar.py — Markdown diagnostics and optional cleanup",
        "pt": "limpar.py — diagnóstico e limpeza opcional de Markdown",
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
        "en": "Remove page furniture using aligned Docling evidence",
        "pt": "Remover elementos de página com evidência alinhada do Docling",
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
    "farejar.cli.memoria": {
        "en": "Also search the research-trail memory (excavations, sniffs, concepts, relations, seams, digests)",
        "pt": "Incluir explicitamente a memória do percurso (escavações, farejadas, conceitos, relações, costuras, digestões)",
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
        "en": "Generate readings and interpretive sheets from Markdown sources",
        "pt": "Gerar leituras e fichas interpretativas de fontes Markdown",
    },
    "roer.cli.pasta": {
        "en": "Folder with reference .md files",
        "pt": "Pasta com os .md de referências",
    },
    "roer.cli.saida": {
        "en": "Sheets output folder",
        "pt": "Pasta de saída das fichas",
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
    "roer.cli.sqlite": {
        "en": "Arrumar catalog for source verification and provenance",
        "pt": "Catálogo do Arrumar para verificação das fontes e proveniência",
    },
    "roer.cli.chunk_palavras": {
        "en": "Maximum number of words per chunk",
        "pt": "Número máximo de palavras por chunk",
    },
    "roer.cli.chunk_sobrep": {
        "en": "Overlap word count between chunks",
        "pt": "Número de palavras de sobreposição entre chunks",
    },
    "roer.cli.sem_sqlite": {
        "en": "Save the output files without registering them in the catalog",
        "pt": "Salva os arquivos sem registrar os derivados no catálogo",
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
        "en": "Require prior readings and condensation rounds in the {orc} token cache",
        "pt": "Exige leituras e rodadas de condensação anteriores no cache de {orc} tokens",
    },
    "roer.cli.orc_ficha_openai": {
        "en": "OpenAI output limit for the final sheet",
        "pt": "Limite de saída da ficha final pela OpenAI",
    },
    "roer.cli.retomar_ficha": {
        "en": "Require valid cache for all condensations and readings in completo mode",
        "pt": "Exige cache válido para todas as condensações e leituras do modo completo",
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
        "en": "In fichar mode, require valid cached textual readings",
        "pt": "Em fichar, exige leituras textuais válidas no cache",
    },
    "roer.cli.orc_sint_ollama": {
        "en": "Local JSON condensation limits per round; the last applies to subsequent rounds",
        "pt": "Limites do fluxo JSON local por rodada; o último vale para as seguintes",
    },
    "roer.err.retomar_md_json": {
        "en": "--retomar-markdown-para-json requires modo fichar, --arquivo, and JSON format",
        "pt": "--retomar-markdown-para-json exige modo fichar, um arquivo e formato JSON",
    },
    "roer.err.orc_local": {
        "en": "Local condensation budget must be positive",
        "pt": "O orçamento de condensação local deve ser positivo",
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
        "en": "Local condensation and sheet parameters require Ollama",
        "pt": "Os parâmetros locais de condensação e ficha exigem Ollama",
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
        "pt": "O orçamento de condensação deve ser positivo",
    },
    "roer.err.rodada_intervalo": {
        "en": "Resume round out of range",
        "pt": "Rodada de retomada fora do intervalo",
    },
    "roer.err.rodada_openai": {
        "en": "Round resume requires OpenAI sheet provider and a specific file",
        "pt": "A retomada por rodada exige ficha OpenAI e um arquivo específico",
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
