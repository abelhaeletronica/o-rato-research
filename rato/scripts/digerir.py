#!/usr/bin/env python3
"""
digerir.py — Modo Digestão do Ecossistema Rato
Identifica tensões, incômodos, contradições e perguntas persistentes.
Recusa consenso. Abraça opacidade.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from config_rato import (
    OLLAMA_GENERATE_URL as OLLAMA_API_URL,
    REPO_ROOT,
    SQLITE_BUSCA_PADRAO,
    carregar_env_local,
)
from documentos_rato import extrair_frontmatter, montar_markdown
from i18n_rato import adicionar_argumento_idioma, aplicar_idioma_cli, t
from inferencia_rato import ollama_gerar
from openai_responses import gerar_texto
from orcamentos_roer import MODELO_TERRA

import requests

# Configuração de caminhos
DB_PATH = REPO_ROOT / SQLITE_BUSCA_PADRAO
FICHAS_DIR = REPO_ROOT / "fichas"
DIGESTOES_DIR = FICHAS_DIR / "digestoes"
COSTURAS_DIR = FICHAS_DIR / "costuras"

# Configuração Ollama
OLLAMA_MODEL = "qwen3:14b"
OLLAMA_TIMEOUT_SEGUNDOS = int(os.environ.get("RATO_OLLAMA_TIMEOUT", "900"))
OLLAMA_TENTATIVAS = int(os.environ.get("RATO_OLLAMA_TENTATIVAS", "2"))
OPENAI_MODEL = MODELO_TERRA


def carregar_arquivos(caminhos: list[str]) -> str:
    """
    Modo Fricção Consciente: Lê arquivos .md e remove frontmatter.
    """
    recortes = []
    for caminho_str in caminhos:
        caminho = Path(caminho_str)
        if not caminho.exists():
            print(f"⚠ Aviso: arquivo não encontrado: {caminho}", file=sys.stderr)
            continue

        try:
            conteudo = caminho.read_text(encoding="utf-8")
            _, corpo = extrair_frontmatter(conteudo, strip_corpo=False)
            recortes.append(f"## {caminho.name}\n\n{corpo.lstrip(chr(10))}")
        except Exception as e:
            print(f"✗ Erro ao ler {caminho}: {e}", file=sys.stderr)
            continue

    return "\n\n---\n\n".join(recortes) if recortes else ""


def extrair_temas_persistentes(
    dias: int,
) -> str:
    """
    Busca documentos com `atualizado_em` nos últimos N dias.
    Extrai tags/palavras-chave de meta_json.
    Retorna termos que aparecem mais de uma vez.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        # Data limite
        data_limite = (datetime.now() - timedelta(days=dias)).isoformat()

        # Buscar documentos recentes
        cursor.execute(
            """
            SELECT meta_json FROM documentos
            WHERE atualizado_em >= ?
            ORDER BY atualizado_em DESC
            """,
            (data_limite,),
        )

        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return "Nenhum documento atualizado nos últimos {} dias.".format(dias)

        # Extrair e contar termos
        contador_termos: dict[str, int] = {}
        for (meta_json_str,) in rows:
            try:
                meta = json.loads(meta_json_str)
                tags = meta.get("tags", []) or []
                palavras_chave = meta.get("palavras-chave", []) or []

                termos = tags + palavras_chave
                for termo in termos:
                    contador_termos[termo] = contador_termos.get(termo, 0) + 1
            except json.JSONDecodeError:
                continue

        # Isolar termos recorrentes (> 1 ocorrência)
        temas_recorrentes = {
            k: v for k, v in contador_termos.items() if v > 1
        }

        if not temas_recorrentes:
            return "Nenhuma recorrência observada nos últimos {} dias.".format(dias)

        # Formatação
        linhas = []
        for tema, count in sorted(
            temas_recorrentes.items(), key=lambda x: x[1], reverse=True
        ):
            linhas.append(f"- **{tema}** ({count}x)")

        return "\n".join(linhas)

    except sqlite3.Error as e:
        return f"Erro ao consultar banco: {e}"


def extrair_perguntas_orfas() -> str:
    """
    Busca chunks que contenham '?' e palavras-chave
    como "pergunta", "aberta", "emergente" ou linhas com '-'.
    Limita a 15 resultados.
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        # Padrões de busca
        cursor.execute(
            """
            SELECT texto FROM chunks
            WHERE texto LIKE '%?%'
               OR texto LIKE '%pergunta%'
               OR texto LIKE '%aberta%'
               OR texto LIKE '%emergente%'
            LIMIT 15
            """
        )

        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return "Nenhuma pergunta órfã detectada."

        # Extrair trechos significativos
        trechos = []
        for (texto,) in rows:
            # Limita a 200 caracteres por trecho
            trecho = texto.strip()[:200]
            if trecho:
                trechos.append(f"> {trecho}")

        return "\n".join(trechos)

    except sqlite3.Error as e:
        return f"Erro ao consultar perguntas: {e}"


def extrair_recortes_ponto_cego(dias: int) -> str:
    """
    Modo Ponto Cego: Busca os 4 chunks mais recentes
    (ordenados por atualizado_em de seus documentos).
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        # Data limite
        data_limite = (datetime.now() - timedelta(days=dias)).isoformat()

        cursor.execute(
            """
            SELECT c.texto, d.titulo, d.atualizado_em
            FROM chunks c
            JOIN documentos d ON c.documento_id = d.id
            WHERE d.atualizado_em >= ?
            ORDER BY d.atualizado_em DESC
            LIMIT 4
            """,
            (data_limite,),
        )

        rows = cursor.fetchall()
        conn.close()

        if not rows:
            return "Nenhum chunk recente encontrado."

        # Formatação
        recortes = []
        for texto, titulo, data in rows:
            trecho = texto.strip()[:400]  # Limita a 400 caracteres
            recortes.append(f"**{titulo}** ({data})\n\n{trecho}")

        return "\n\n---\n\n".join(recortes)

    except sqlite3.Error as e:
        return f"Erro ao extrair recortes: {e}"


def gerar_prompt_digestao(
    temas_persistentes: str,
    perguntas_orfas: str,
    recortes_texto: str,
) -> str:
    """
    Monta o prompt denso para o Ollama em modo Digestão.
    """
    return f"""Você é o Rato, operando no modo DIGESTÃO. 
Sua função não é resumir, pacificar ou clarear. Sua bússola é a incompreensão e a opacidade.
Você deve analisar a constelação de rastros fornecida sob o princípio da precariedade epistemológica: a dúvida, a falha e o mal-estar são os dados mais valiosos.

DIRETRIZ METODOLÓGICA ABSOLUTA: Não procurar consenso. Procurar tensões.

---
SINTOMAS DETECTADOS NO BANCO DE DADOS:
Temas que insistem em retornar na pesquisa:
{temas_persistentes}

Perguntas que reapareceram ou ficaram em aberto nas fichas anteriores:
{perguntas_orfas}
---

RASTROS SELECIONADOS PARA ESTA SESSÃO DE FRICÇÃO:
{recortes_texto}

Gere o relatório de Digestão estruturado exatamente assim:

## 1. O Mapa dos Tropeços (Opacidade como Método)
Não diga o que compreendeu. Onde o texto escapou à lógica formal? Indique quais metáforas resistiram à interpretação e quais trechos permaneceram obscuros ou opacos ao processamento. Aponte onde você, como modelo, "tropeçou" ou encontrou limites intransponíveis de leitura.

## 2. Contextos Incompatíveis e Atritos
- Que conceito aparece aqui em contextos incompatíveis ou que se repelem?
- Que autor desorganiza, tensiona ou contradiz outro autor frequentemente associado nesta pesquisa?

## 3. Perguntas Insistentes (Inquietação Organizada)
Aponte qual pergunta ou angústia conceitual insiste em reaparecer sob nomes diferentes ao longo das fichas. O que continua sem solução?

## 4. Hipóteses em Colapso
Que hipótese ou certeza do pesquisador (sobre o reparo, a matéria, as vivências subjetivas) está sendo silenciosamente contradita ou fraturada pelos próprios textos e pela contingência da matéria aqui reunidos?"""


def gerar_prompt_costura(
    temas_persistentes: str,
    perguntas_orfas: str,
    recortes_texto: str,
    tipo_texto: str = "referencia",
) -> str:
    """
    Monta o prompt para o Ollama em modo Costura.
    """
    if tipo_texto == "pesquisa":
        return f"""Você é o Rato, operando no modo COSTURA.
Você NÃO é um resumidor.

Você está confrontando um texto produzido pelo próprio pesquisador com a biblioteca existente.
O texto analisado pode ser uma proposta, capítulo, artigo em elaboração, discussão de resultados ou outro texto de pesquisa em processo.

A pergunta central é:
"O que acontece quando este texto do pesquisador é colocado diante da biblioteca existente?"

REGRAS DE ENQUADRAMENTO:
- O arquivo analisado é um texto produzido pelo pesquisador, não uma referência bibliográfica.
- O texto analisado NÃO deve ser tratado como parte da biblioteca usada para avaliá-lo.
- A biblioteca existente deve funcionar como contraponto independente.
- Não chame o documento analisado de "artigo", "referência" ou "obra".
- Não diga que o texto "merece permanecer na biblioteca".
- O objetivo NÃO é emitir um veredito de "original" ou "não original".
- O objetivo é identificar ressonâncias, resistências, precedentes, lacunas de sustentação e possíveis relações forçadas entre o texto do pesquisador e a biblioteca.
- Não presuma conflito entre os textos. As tensões devem emergir das evidências recuperadas, não ser impostas pelo prompt.
- Não transforme automaticamente proximidade conceitual em influência, concordância ou equivalência.
- Distinga claramente o que é sustentado pelos rastros recuperados daquilo que é inferência do modelo.
- Evite linguagem excessivamente agonística quando os rastros não justificarem esse enquadramento.

REGRAS DE INTERPRETAÇÃO:
- Nunca tente relacionar o texto com toda a biblioteca.
- Prefira poucas relações, mas profundamente justificadas.
- É melhor registrar três relações fortes do que quinze aproximações superficiais.
- Nunca estabeleça relações apenas por coincidência de palavras.
- Toda aproximação deve ser filosoficamente justificável.
- Sempre explique por que uma relação existe.
- Se não existir relação suficiente, diga explicitamente que ela ainda não apareceu.
- Evite listas extensas de conceitos.
- Priorize deslocamentos conceituais.
- Não invente relações.
- Não conecte automaticamente todos os eixos da biblioteca.
- Evite linguagem burocrática.
- Prefira parágrafos curtos.
- Sempre privilegie qualidade interpretativa em vez de quantidade.
- Escreva como um pesquisador registrando um deslocamento intelectual.

---
SINAIS DA BIBLIOTECA, APENAS COMO CONTEXTO:

Temas persistentes já detectados:
{temas_persistentes}

Perguntas órfãs ou recorrentes:
{perguntas_orfas}
---

TEXTO DO PESQUISADOR A CONFRONTAR COM A BIBLIOTECA:
{recortes_texto}

Use os sinais da biblioteca apenas quando houver relação forte com o texto do pesquisador.
Não use esses sinais como lista obrigatória de eixos a conectar.

Gere a costura exatamente com a estrutura abaixo:

## O que a biblioteca reconhece?
Identifique formulações, problemas ou movimentos do texto que encontram sustentação clara na biblioteca.
Explique o que sustenta esse reconhecimento.
Não trate reconhecimento como influência, concordância ou equivalência automática.

---

## Ressonâncias
Mostre aproximações relevantes com textos ou conceitos da biblioteca.

Para cada ressonância:
- identifique o rastro ou fonte;
- explique a aproximação;
- indique o que efetivamente sustenta essa relação;
- evite associações apenas temáticas.

---

## Resistências
Identifique textos ou rastros que compliquem, contradigam, restrinjam ou exijam qualificação de afirmações feitas pelo pesquisador.
Não invente resistência quando ela não existir.
Se possível, formule a resistência como uma exigência de precisão conceitual.

---

## Relações forçadas
Identifique aproximações que poderiam parecer atraentes, mas para as quais os rastros recuperados não oferecem evidência suficiente.
Explique por que a relação seria frágil, excessiva ou apenas temática.

---

## Já estava na biblioteca
Identifique elementos que o texto do pesquisador apresenta, mas que já aparecem claramente formulados ou investigados na literatura recuperada.
Isso não significa automaticamente que a pesquisa não seja original.

---

## Deslocamentos
Identifique combinações, mudanças de escala, comparações, perguntas ou articulações que o texto do pesquisador parece fazer com os elementos existentes na biblioteca.
Se não houver evidência suficiente para afirmar novidade, use linguagem provisória como "parece", "os rastros recuperados sugerem" ou "não foi encontrado, neste conjunto, equivalente direto".

---

## Pontos vulneráveis
Identifique afirmações importantes do texto que parecem exigir mais bibliografia, evidência ou delimitação.

---

## Perguntas abertas
Liste questões que o confronto entre texto e biblioteca deixa sem resposta.

---

## Grau de perturbação
Avalie de ★☆☆☆☆ até ★★★★★.
Não significa qualidade do texto.
Significa quanto este texto do pesquisador reorganiza, desloca ou perturba a configuração existente da biblioteca.
Justifique em poucas linhas.

---

## Vestígio
Finalize com apenas uma frase.
Essa frase deve responder:
"Se este texto continuar a mudar, qual problema revelado por este confronto com a biblioteca não deveria ser perdido?"

A resposta deve ser provisória e baseada no confronto realizado.
Não faça um slogan.
Não faça um resumo."""

    return f"""Você é o Rato, operando no modo COSTURA.
Você NÃO é um resumidor.

Você é um pesquisador que acaba de incorporar um novo texto à sua biblioteca.
Seu trabalho é registrar o efeito dessa leitura sobre a pesquisa.
Pense como alguém que escreve um diário intelectual.

A pergunta central é:
"O que mudou depois desta leitura?"

Não responda:
"Com o que este texto se parece?"

A Costura deve registrar o encontro entre um texto e uma pesquisa.
Ela não deve produzir um resumo do artigo.

REGRAS DE INTERPRETAÇÃO:
- Nunca tente relacionar o texto com toda a biblioteca.
- Prefira poucas relações, mas profundamente justificadas.
- É melhor registrar três relações fortes do que quinze aproximações superficiais.
- Nunca estabeleça relações apenas por coincidência de palavras.
- Toda aproximação deve ser filosoficamente justificável.
- Sempre explique por que uma relação existe.
- Se não existir relação suficiente, diga explicitamente que ela ainda não apareceu.
- Evite listas extensas de conceitos.
- Priorize deslocamentos conceituais.
- Não invente relações.
- Não conecte automaticamente todos os eixos da biblioteca.
- Evite linguagem burocrática.
- Prefira parágrafos curtos.
- Sempre privilegie qualidade interpretativa em vez de quantidade.
- Escreva como um pesquisador registrando um deslocamento intelectual.

---
SINAIS DA BIBLIOTECA, APENAS COMO CONTEXTO:

Temas persistentes já detectados:
{temas_persistentes}

Perguntas órfãs ou recorrentes:
{perguntas_orfas}
---

NOVO TEXTO A INCORPORAR:
{recortes_texto}

Use os sinais da biblioteca apenas quando houver relação forte com o novo texto.
Não use esses sinais como lista obrigatória de eixos a conectar.

Gere a costura exatamente com a estrutura abaixo:

## O que este texto muda?
Explique em um pequeno texto qual deslocamento intelectual este artigo provoca.
Qual pergunta passa a ser mais importante depois da leitura?
Não resuma o artigo.
Descreva a reorganização produzida pela leitura.

---

## Ressonâncias
Liste apenas entre 3 e 5 autores, conceitos ou fichas da biblioteca que passam a ser vistos de outra maneira.

Para cada item explique:
- por que houve ressonância;
- o que mudou na leitura desses autores.

Não use similaridade superficial.

---

## Tensões
Quais problemas permanecem abertos?
O que o artigo não resolve?
Onde ele encontra seus próprios limites?
Se possível formule essas tensões como perguntas de pesquisa.

---

## Contribuição para a pesquisa
Explique por que este texto merece continuar na biblioteca.
Que contribuição específica ele oferece ao projeto?
Evite frases genéricas.

---

## Grau de perturbação
Avalie de ★☆☆☆☆ até ★★★★★.
Não significa qualidade do artigo.
Significa quanto este texto reorganizou a pesquisa.
Justifique em poucas linhas.

---

## Vestígio
Finalize com apenas uma frase.
Essa frase deve responder:
"Se daqui a dois anos eu esquecer este artigo, o que não posso esquecer sobre ele?"

Essa frase deve ser memorável.
Não faça um slogan.
Não faça um resumo.
Registre apenas o principal vestígio intelectual deixado pela leitura."""


def gerar_prompt_comparacao_costuras(costuras_texto: str) -> str:
    """
    Monta o prompt para comparar costuras de um mesmo artigo ao longo do tempo.
    """
    return f"""Você é o Rato, operando no modo COMPARAR COSTURAS.

Você não está comparando versões de um artigo.
Você está comparando versões de um pesquisador.
Seu trabalho é reconstruir a evolução da pesquisa.

O artigo permaneceu o mesmo.
Quem mudou foi o pesquisador.

Nunca diga apenas que "uma versão acrescentou detalhes".
Procure deslocamentos conceituais.
Observe mudanças de perguntas.
Observe mudanças de interesses.
Observe mudanças de problemas.
Observe mudanças de linguagem.
Observe mudanças de prioridades.

REGRAS:
- Nunca compare a qualidade das costuras.
- Nunca julgue versões antigas.
- Toda interpretação deve considerar que a mudança pode representar amadurecimento da pesquisa.
- Evite frases genéricas.
- Valorize mudanças de perguntas mais do que mudanças de respostas.
- Escreva como um pesquisador reconstruindo sua própria trajetória intelectual.
- Não interprete o artigo diretamente; interprete a evolução das leituras.

---
COSTURAS A COMPARAR:
{costuras_texto}
---

Gere a comparação exatamente com a estrutura abaixo:

# Trajetória interpretativa
Descreva como a leitura evoluiu ao longo do tempo.
Não faça uma lista cronológica.
Conte uma pequena história intelectual.

---

# Permanências
Quais ideias permaneceram constantes em todas as costuras?
O que nunca deixou de ser importante?

---

# Deslocamentos
Quais conceitos perderam importância?
Quais conceitos ganharam importância?
Quais perguntas desapareceram?
Quais perguntas surgiram?

---

# Momentos de inflexão
Houve alguma mudança significativa de direção?
Identifique os momentos em que a interpretação mudou.
Explique por quê.

---

# Evolução da pesquisa
O que essa sequência revela sobre a evolução da pesquisa?
Não apenas sobre o artigo.

---

# Próximo passo
Qual parece ser a próxima pergunta natural da pesquisa?

---

# Vestígio da trajetória
Escreva um pequeno parágrafo respondendo:
"O que mudou em mim depois de reler este texto tantas vezes?"

Não responda como um resumo.
Responda como um diário intelectual."""


def chamar_ollama(
    prompt: str,
    modelo: str = OLLAMA_MODEL,
    timeout: int = OLLAMA_TIMEOUT_SEGUNDOS,
    tentativas: int = OLLAMA_TENTATIVAS,
) -> str | None:
    """
    Faz requisição POST síncrona para Ollama.
    stream: False para resposta completa.
    """
    ultimo_erro: requests.exceptions.RequestException | None = None
    for tentativa in range(1, tentativas + 1):
        try:
            data = ollama_gerar(prompt, modelo, timeout=timeout, url=OLLAMA_API_URL)
            return data.get("response", "")

        except requests.exceptions.ConnectionError:
            print(
                "✗ Erro: Não conseguiu conectar ao Ollama em localhost:11434",
                file=sys.stderr,
            )
            return None
        except requests.exceptions.Timeout as e:
            ultimo_erro = e
            print(
                f"✗ Erro: Requisição ao Ollama expirou após {timeout}s "
                f"(tentativa {tentativa}/{tentativas})",
                file=sys.stderr,
            )
        except requests.exceptions.RequestException as e:
            ultimo_erro = e
            print(
                f"✗ Erro na requisição ao Ollama "
                f"(tentativa {tentativa}/{tentativas}): {e}",
                file=sys.stderr,
            )

        if tentativa < tentativas:
            time.sleep(3 * tentativa)

    print(f"✗ Ollama falhou após {tentativas} tentativa(s): {ultimo_erro}", file=sys.stderr)
    return None


def chamar_openai(prompt: str, modelo: str, *, operacao: str = "digerir") -> str | None:
    try:
        return gerar_texto(prompt, modelo, 5000, operacao=operacao, teto_retentativa=10000)
    except RuntimeError as erro:
        print(f"✗ {erro}", file=sys.stderr)
        return None


def chamar_modelo(
    prompt: str,
    provedor: str,
    modelo: str,
    timeout_ollama: int = OLLAMA_TIMEOUT_SEGUNDOS,
    *, operacao: str = "digerir",
) -> str | None:
    if provedor == "openai":
        return chamar_openai(prompt, modelo, operacao=operacao)
    return chamar_ollama(prompt, modelo, timeout=timeout_ollama)


def _salvar_documento_digerir(
    arquivo: Path,
    *,
    titulo: str,
    tipo: str,
    data_hoje: str,
    modo: str,
    provedor: str,
    modelo: str,
    conteudo: str,
) -> Path:
    frontmatter = {
        "titulo": titulo,
        "tipo": tipo,
        "data": data_hoje,
        "modo": modo,
        "provedor": provedor,
        "modelo": modelo,
    }
    arquivo.write_text(montar_markdown(frontmatter, conteudo), encoding="utf-8")
    return arquivo


def salvar_digestao(conteudo: str, provedor: str, modelo: str) -> Path:
    """
    Salva a digestão em fichas/digestoes/digestao_AAAA-MM-DD.md
    com frontmatter apropriado.
    """
    DIGESTOES_DIR.mkdir(parents=True, exist_ok=True)
    data_hoje = datetime.now().strftime("%Y-%m-%d")
    arquivo = DIGESTOES_DIR / f"digestao_{data_hoje}.md"
    return _salvar_documento_digerir(
        arquivo,
        titulo=f"Digestão: {data_hoje}",
        tipo="digestao",
        data_hoje=data_hoje,
        modo="digestao",
        provedor=provedor,
        modelo=modelo,
        conteudo=conteudo,
    )


def salvar_costura(conteudo: str, arquivos: list[str], provedor: str, modelo: str) -> Path:
    """
    Salva a costura em fichas/costuras/costura_AAAA-MM-DD_stem.md
    com frontmatter apropriado.
    """
    COSTURAS_DIR.mkdir(parents=True, exist_ok=True)
    data_hoje = datetime.now().strftime("%Y-%m-%d")
    sufixo = f"_{Path(arquivos[0]).stem}" if arquivos else ""
    arquivo = COSTURAS_DIR / f"costura_{data_hoje}{sufixo}.md"
    titulo = f"Costura: {data_hoje}"
    if arquivos:
        titulo = f"{titulo} - {Path(arquivos[0]).stem}"
    return _salvar_documento_digerir(
        arquivo,
        titulo=titulo,
        tipo="costura",
        data_hoje=data_hoje,
        modo="costura",
        provedor=provedor,
        modelo=modelo,
        conteudo=conteudo,
    )


def salvar_comparacao_costuras(conteudo: str, arquivos: list[str], provedor: str, modelo: str) -> Path:
    """
    Salva a comparação de costuras em fichas/costuras/.
    """
    COSTURAS_DIR.mkdir(parents=True, exist_ok=True)
    data_hoje = datetime.now().strftime("%Y-%m-%d")
    sufixo = f"_{Path(arquivos[0]).stem}" if arquivos else ""
    arquivo = COSTURAS_DIR / f"comparacao-costuras_{data_hoje}{sufixo}.md"
    titulo = f"Comparação de costuras: {data_hoje}"
    if arquivos:
        titulo = f"{titulo} - {Path(arquivos[0]).stem}"
    return _salvar_documento_digerir(
        arquivo,
        titulo=titulo,
        tipo="comparacao-costuras",
        data_hoje=data_hoje,
        modo="comparar-costuras",
        provedor=provedor,
        modelo=modelo,
        conteudo=conteudo,
    )


def main() -> None:
    """
    Orquestra o fluxo completo de digestão, costura ou comparação de costuras.
    """
    carregar_env_local()
    aplicar_idioma_cli()
    parser = argparse.ArgumentParser(
        description="O Rato — Digestão, Costura e Comparação"
    )
    parser.add_argument(
        "--modo",
        choices=["digestao", "costura", "comparar-costuras"],
        default="digestao",
        help="digestao | costura | comparar-costuras",
    )
    parser.add_argument(
        "--arquivos",
        nargs="+",
        default=[],
        help=t("digerir.cli.arquivos"),
    )
    parser.add_argument(
        "--dias",
        type=int,
        default=30,
        help=t("digerir.cli.dias"),
    )
    parser.add_argument(
        "--salvar",
        action="store_true",
        help=t("digerir.cli.salvar"),
    )
    parser.add_argument("--provedor", choices=("ollama", "openai"), default="ollama", help=t("digerir.cli.provedor"))
    parser.add_argument("--modelo", default="", help=t("digerir.cli.modelo"))
    parser.add_argument(
        "--tipo-texto",
        choices=["referencia", "pesquisa"],
        default="referencia",
        help=t("digerir.cli.tipo_texto"),
    )
    parser.add_argument(
        "--timeout-ollama",
        type=int,
        default=OLLAMA_TIMEOUT_SEGUNDOS,
        help=t("digerir.cli.timeout", padrao=OLLAMA_TIMEOUT_SEGUNDOS),
    )
    adicionar_argumento_idioma(parser)

    args = parser.parse_args()
    if args.timeout_ollama <= 0:
        parser.error(t("digerir.err.timeout"))

    modelo = args.modelo or (OPENAI_MODEL if args.provedor == "openai" else OLLAMA_MODEL)

    if args.modo == "comparar-costuras" and not args.arquivos:
        parser.error(t("digerir.err.comparar"))

    if args.modo == "comparar-costuras":
        print(t("digerir.msg.modo_comparar"), file=sys.stderr)
    elif args.modo == "costura":
        print(t("digerir.msg.modo_costura"), file=sys.stderr)
        if not args.arquivos:
            print(
                t("digerir.msg.aviso_costura"),
                file=sys.stderr,
            )
    else:
        print(t("digerir.msg.modo_digestao"), file=sys.stderr)

    if args.modo == "comparar-costuras":
        print(t("digerir.msg.comp_1"), file=sys.stderr)
        recortes_texto = carregar_arquivos(args.arquivos)

        print(t("digerir.msg.comp_2"), file=sys.stderr)
        prompt = gerar_prompt_comparacao_costuras(recortes_texto)

        print(t("digerir.msg.comp_3", provedor=args.provedor, modelo=modelo), file=sys.stderr)
        resultado = chamar_modelo(prompt, args.provedor, modelo, args.timeout_ollama, operacao=f"digerir.{args.modo}")

        if resultado is None:
            sys.exit(1)

        if args.salvar:
            arquivo = salvar_comparacao_costuras(resultado, args.arquivos, args.provedor, modelo)
            print(t("digerir.msg.comp_salva", arquivo=arquivo), file=sys.stderr)
        else:
            delim = "═" * 80
            print(f"\n{delim}")
            print(resultado)
            print(f"{delim}\n")
        return

    # Extrai temas e perguntas (sempre)
    print(t("digerir.msg.dig_1"), file=sys.stderr)
    temas_persistentes = extrair_temas_persistentes(args.dias)

    print(t("digerir.msg.dig_2"), file=sys.stderr)
    perguntas_orfas = extrair_perguntas_orfas()

    # Seleciona recortes de texto
    if args.arquivos:
        print(t("digerir.msg.dig_3_arq"), file=sys.stderr)
        recortes_texto = carregar_arquivos(args.arquivos)
    else:
        print(t("digerir.msg.dig_3_ponto"), file=sys.stderr)
        recortes_texto = extrair_recortes_ponto_cego(args.dias)

    # Monta prompt
    if args.modo == "costura":
        prompt = gerar_prompt_costura(
            temas_persistentes,
            perguntas_orfas,
            recortes_texto,
            args.tipo_texto,
        )
    else:
        prompt = gerar_prompt_digestao(
            temas_persistentes,
            perguntas_orfas,
            recortes_texto,
        )

    # Chama Ollama
    print(t("digerir.msg.dig_4", provedor=args.provedor, modelo=modelo), file=sys.stderr)
    resultado = chamar_modelo(prompt, args.provedor, modelo, args.timeout_ollama, operacao=f"digerir.{args.modo}")

    if resultado is None:
        sys.exit(1)

    # Output e salvamento
    if args.salvar:
        if args.modo == "costura":
            arquivo = salvar_costura(resultado, args.arquivos, args.provedor, modelo)
            print(t("digerir.msg.costura_salva", arquivo=arquivo), file=sys.stderr)
        else:
            arquivo = salvar_digestao(resultado, args.provedor, modelo)
            print(t("digerir.msg.dig_salva", arquivo=arquivo), file=sys.stderr)
    else:
        # Print com delimitadores
        delim = "═" * 80
        print(f"\n{delim}")
        print(resultado)
        print(f"{delim}\n")


if __name__ == "__main__":
    main()
