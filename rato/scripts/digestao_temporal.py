"""Recuperação lexical efêmera dos vestígios do percurso. Não acessa o índice do corpus."""
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass, replace
import json
import re
import sqlite3
import unicodedata

from documentos_rato import separar_frontmatter
from percurso import Evento, PASTAS, dia, normalizar
from prompts_digerir import pedido_digestao_temporal
from segmentacao_arrumar import intervalos_flexiveis

TIPOS = {*PASTAS.values(), "Pesquisa", "Sala IA", "Busca", "Reflexão", "Interpretação"}
MAX_EVIDENCIAS = 20
MAX_POR_MES = 5


@dataclass(frozen=True)
class Evidencia:
    evento: Evento
    inicio: int
    fim: int
    trecho: str
    repeticoes: tuple[Evento, ...] = ()
    secao: str = ""


INTEGRAIS = {"Pesquisa", "Reflexão", "Sala IA", "Busca"}
INTERPRETATIVOS = {"Farejar", "Digestão", "Costura", "Conceito", "Interpretação", "Relação"}
TITULO = re.compile(r"(?m)^[ \t]{0,3}(#{1,6})[ \t]+(.+)$")


def secoes(corpo):
    """Mantém a hierarquia efetiva, inclusive se os níveis Markdown saltarem."""
    pilha = []
    a = 0
    for m in TITULO.finditer(corpo):
        if m.start() > a:
            yield a, m.start(), " / ".join(t for _, t in pilha)
        nivel = len(m[1])
        while pilha and pilha[-1][0] >= nivel:
            pilha.pop()
        pilha.append((nivel, m[2].strip()))
        a = m.start()
    if a < len(corpo):
        yield a, len(corpo), " / ".join(t for _, t in pilha)


def prioridade(tipo, secao):
    if tipo not in INTERPRETATIVOS:
        return 0
    # O primeiro título pode ser apenas a pergunta que nomeia a ficha.
    titulo = normalizar(secao.split(" / ")[-1])
    if re.search(r"consulta|resultados da busca|rastros usados|referencias|palavras.chave", titulo):
        return 2
    categorias = (r"hipotese|tensao|tensoes|atrito|contradi|incompativ|resistencia"
                  if tipo in {"Digestão", "Costura"} else
                  r"hipotese|tensao|tensoes|ressonancia|interpret|analise|leitura critica|aproximacao|posicoes|avaliando")
    return 0 if re.search(categorias, normalizar(secao)) else 1


def janelas(tipo, corpo):
    """Índice curto para BM25, contexto literal maior para a interpretação."""
    integral = tipo in INTEGRAIS and len(corpo.split()) <= 1000 and len(corpo) <= 9000
    if tipo == "Busca":
        yield corpo, 0, len(corpo), ""
        return
    partes = [(0, len(corpo), "")] if integral else secoes(corpo)
    for a, b, secao in partes:
        bloco = corpo[a:b]
        if not integral and secao and not TITULO.sub("", bloco).strip():
            continue
        secao_curta = tipo in INTERPRETATIVOS and len(bloco.split()) <= 480
        cortes = list(intervalos_flexiveis(bloco, [], minimo=40, alvo=120, maximo=190))
        for i, (x, y) in enumerate(cortes):
            if integral:
                lo, hi = 0, len(corpo)
            elif secao_curta:
                lo, hi = a, b
            else:
                lo = a + cortes[max(0, i-1)][0]
                hi = a + cortes[min(len(cortes)-1, i+1)][1]
            yield bloco[x:y], lo, hi, secao


def agrupar_buscas(candidatos):
    """A repetição ocupa uma vaga por mês. Preserva dias, escolhas e IDs."""
    grupos = defaultdict(list)
    for ev in candidatos:
        e = ev.evento
        chave = e.id
        if e.tipo == "Busca":
            consulta = unicodedata.normalize("NFC", e.consulta or e.titulo).casefold()
            chave = (e.dia[:7], " ".join(consulta.rstrip(" .?!").split()))
        grupos[chave].append(ev)
    for grupo in grupos.values():
        grupo.sort(key=lambda ev: (ev.evento.dia, ev.evento.id))
        yield replace(grupo[0], repeticoes=tuple(ev.evento for ev in grupo[1:]))


def registros_selecionados(evidencias):
    return [e for ev in evidencias for e in (ev.evento, *ev.repeticoes)]


def expressao(questao):
    from farejar import termos_consulta
    termos = termos_consulta(unicodedata.normalize("NFC", questao))
    termos = list(dict.fromkeys(t for t in termos if t not in {
        "como", "qual", "quais", "onde", "quando", "entre", "sobre", "aos", "nas", "nos",
        "pela", "pelo", "essa", "esse", "foi", "são", "uma", "que"
    } and any(c.isalnum() for c in t)))
    if not termos:
        raise ValueError("Indique pelo menos um termo significativo com três ou mais caracteres.")
    return " OR ".join(f'"{t}"' for t in termos)


def distribuir(candidatos):
    """Uma rodada por mês antes de repetir qualquer mês. Amostra uniforme se necessário."""
    meses = defaultdict(list)
    vistos = set()
    for ev in candidatos:
        mes = ev.evento.dia[:7]
        if ev.evento.id not in vistos:
            meses[mes].append(ev)
            vistos.add(ev.evento.id)
    # Conserva o ranking dentro de cada rodada de tipos distintos.
    for mes, itens in meses.items():
        ocorrencias = defaultdict(int)
        ordem = []
        for ev in itens:
            ordem.append((ocorrencias[ev.evento.tipo], ev))
            ocorrencias[ev.evento.tipo] += 1
        meses[mes] = [ev for _, ev in sorted(ordem, key=lambda par: par[0])]
    escolhidos = []
    for pos in range(MAX_POR_MES):
        rodada = [meses[m][pos] for m in sorted(meses) if len(meses[m]) > pos]
        vagas = MAX_EVIDENCIAS - len(escolhidos)
        if len(rodada) > vagas:
            if vagas == 1:
                rodada = [rodada[len(rodada) // 2]]
            else:
                rodada = [rodada[round(i * (len(rodada)-1) / (vagas-1))] for i in range(vagas)]
        escolhidos.extend(rodada)
        if not rodada or len(escolhidos) == MAX_EVIDENCIAS:
            break
    return sorted(escolhidos, key=lambda x: x.evento.dia)


def recuperar(eventos, questao, inicio="", fim=""):
    if any(v and dia(v) != v for v in (inicio, fim)) or (inicio and fim and inicio > fim):
        raise ValueError("Intervalo inválido. Use AAAA-MM-DD.")
    consulta = expressao(questao)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("""CREATE VIRTUAL TABLE memoria USING fts5(
            texto, evento UNINDEXED, inicio UNINDEXED, fim UNINDEXED, secao UNINDEXED,
            tokenize='unicode61 remove_diacritics 2')""")
        textos = {}
        for i, e in enumerate(eventos):
            if (e.tipo not in TIPOS or not e.dia or e.dia < inicio or (fim and e.dia > fim)):
                continue
            texto = e.ler()
            if texto == "Arquivo indisponível.":
                continue
            textos[i] = texto
            cabecalho, corpo = ("", texto) if e.tipo in {"Sala IA", "Busca"} else separar_frontmatter(texto)
            base = len(cabecalho)
            db.executemany("INSERT INTO memoria VALUES(?,?,?,?,?)", (
                (t, i, base + a, base + b, secao) for t, a, b, secao in janelas(e.tipo, corpo)
            ))
        linhas = db.execute("""SELECT evento, inicio, fim, secao, bm25(memoria) FROM memoria
                            WHERE memoria MATCH ? ORDER BY bm25(memoria), rowid""", (consulta,))
        melhores = {}
        for i, a, b, secao, score in linhas:
            e = eventos[i]
            chave = (prioridade(e.tipo, secao), score)
            if i not in melhores or chave < melhores[i][0]:
                melhores[i] = (chave, Evidencia(e, a, b, textos[i][a:b], secao=secao))
        ordenados = sorted(melhores.values(), key=lambda par: par[0][1])
        return distribuir(agrupar_buscas(ev for _, ev in ordenados))


def dados_pedido(evidencias):
    dados = []
    for n, ev in enumerate(evidencias, 1):
        e = ev.evento
        dados.append(dict(id=f"E{n}", registro=e.dia, tipo=e.tipo, titulo=e.titulo,
                          autoria=e.autoria, origem_data=e.evidencia, trecho=ev.trecho))
        if ev.secao:
            dados[-1]["secao"] = ev.secao
        if ev.repeticoes:
            dados[-1]["consultas_repetidas"] = [
                dict(registro=r.dia, trecho=r.texto) for r in ev.repeticoes]
    return dados


def preparar(evidencias, questao, periodo):
    return pedido_digestao_temporal(questao, periodo, json.dumps(dados_pedido(evidencias), ensure_ascii=False, indent=2))


def montar(resposta, evidencias, periodo):
    citacoes = set(re.findall(r"\[E(\d+)\]", resposta))
    if not citacoes or not citacoes <= {str(i) for i in range(1, len(evidencias)+1)}:
        raise ValueError("O Terra não citou evidências ou citou um identificador inexistente.")
    return resposta.strip() + "\n\n" + anexo_evidencias(evidencias, periodo)


def anexo_evidencias(evidencias, periodo):
    linhas = ["## Evidências selecionadas", "",
              f"Período solicitado · {periodo}", "",
              "FTS5 · BM25 · intervalos de caracteres [início, fim) no registro consultado.", ""]
    for i, ev in enumerate(evidencias, 1):
        e = ev.evento
        linhas.extend([f"### [E{i}] {e.dia} · {e.tipo} · {e.titulo}", "",
                       f"{e.autoria} · {e.evidencia}", "",
                       *([f"Seção · {ev.secao}", ""] if ev.secao else []),
                       f"{e.referencia} · [{ev.inicio}, {ev.fim})", "",
                       *("> " + linha for linha in ev.trecho.splitlines()), ""])
        for r in ev.repeticoes:
            linhas.extend([f"Consulta repetida · {r.dia} · {r.referencia} · [0, {len(r.texto)})", "",
                           *("> " + linha for linha in r.texto.splitlines()), ""])
    return "\n".join(linhas)
