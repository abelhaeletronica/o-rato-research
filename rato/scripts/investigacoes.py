"""Buscas imutáveis, escolhas do leitor e fichas fora da descoberta documental."""

import json
import re
from argparse import Namespace
from pathlib import Path

import farejar as f
from fichas_farejar import identificador, percurso_ficha
from documentos_rato import gravar_json_documental as gravar
from config_rato import REPO_ROOT, carregar_env_local
from orcamentos_roer import MODELO_OLLAMA_PADRAO
from perfis_rato import modelo_embedding_padrao
from ranking_farejar import uid_documental


def ler(path):
    return json.loads(path.read_text(encoding="utf-8"))


MARCA = "<!-- farejar-snapshot-v1\n"
METODOS = {"palavras": "Lexical", "conceitual": "Semântica", "hibrida": "Híbrida",
           "multivetores": "Multivetores"}
NATUREZAS = {"originais": "Textos originais aprovados", "leituras": "Leituras brutas",
             "fichas": "Fichas finais", "todas": "Todas as naturezas habituais"}


def metodos_busca(escolha):
    if escolha == "todos":
        return ["palavras", "conceitual", "hibrida"]
    if escolha not in ("palavras", "conceitual", "hibrida"):
        raise ValueError("Método de busca inválido.")
    return [escolha]


def metodo_resultado(item, estado):
    return item.get("metodo_pesquisa", estado.get("busca", "palavras"))


def snapshot(texto):
    inicio = texto.rfind(MARCA)
    if inicio < 0:
        raise ValueError("Ficha sem registro de investigação.")
    fim = texto.index("\n-->", inicio)
    return json.loads(texto[inicio + len(MARCA):fim])


def confirmado(r):
    return f.original_verificado(r)


def intervalo_resultado(r):
    ev = r.get("evidencia", {})
    if ev.get("estado") != "verificado":
        return None
    origem = r.get("multivetores", {}).get("janela") or ev
    return (origem["caminho"], origem["inicio"], origem["fim"])


def passagens_documentais(canais, documentos, maximo):
    """Mantém a ordem documental e dá a cada recorte uma posição selecionável."""
    grupos = {doc["doc_uid"]: {} for doc in documentos}
    for canal, linhas in canais.items():
        for item in linhas:
            uid = uid_documental(item)
            if uid in grupos:
                grupos[uid].setdefault(canal, []).append(item)
    for pos, doc in enumerate(documentos, 1):
        grupo = grupos[doc["doc_uid"]]
        sem = grupo.get("conceitual", [])
        lex = grupo.get("palavras", [])
        recortes = sem[:maximo]
        if lex and (not sem or maximo > 1):
            intervalo = intervalo_resultado(lex[0])
            if not intervalo or all(intervalo_resultado(r) != intervalo for r in recortes):
                recortes = sem[:maximo-1] + lex[:1]
        for n, r in enumerate(recortes, 1):
            canal = "palavras" if lex and r is lex[0] else "conceitual"
            yield dict(r, doc_uid=doc["doc_uid"], modo_busca=canal, posicao_metodo=pos,
                       posicao_passagem=n, ranking_documental=doc["ranking_documental"],
                       score_rrf=doc["score_rrf"], rrf_unidade="documento",
                       score_hibrido=doc["score_rrf"],
                       ranking_origem={canal: dict(doc["ranking_origem"][canal],
                                                   valor=r.get("score_bm25" if canal == "palavras" else "score"),
                                                   score=r.get("score"))})


def limitar_janelas(itens, limite, maximo):
    grupos = {}
    for item in itens:
        uid = uid_documental(item)
        if not uid or (uid not in grupos and len(grupos) >= limite):
            continue
        grupo = grupos.setdefault(uid, [])
        if len(grupo) < maximo:
            grupo.append(item)
    for pos, grupo in enumerate(grupos.values(), 1):
        for n, item in enumerate(grupo, 1):
            yield dict(item, posicao_metodo=pos, posicao_passagem=n)


def passagem(r):
    return f.texto_exibido(r)


def intervalos_perguntas(texto):
    """Delimita as perguntas na secção própria, incluindo listas numeradas."""
    secao = re.search(
        r"^#{1,4}[ \t]+Perguntas (?:para novas farejadas|geradas).*?$", texto, re.M | re.I
    )
    if not secao:
        return
    inicio = secao.end()
    fim = re.compile(r"^#+[ \t]", re.M).search(texto, inicio)
    limite = fim.start() if fim else len(texto)
    marcadores = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+", re.M)
    def extrair(a, b):
        trecho = texto[a:b]
        pergunta = trecho.strip().strip("*").strip()
        if pergunta.endswith("?"):
            pos = a + trecho.index(pergunta)
            yield pos, pos + len(pergunta), " ".join(pergunta.splitlines())

    for marcador in marcadores.finditer(texto, inicio, limite):
        yield from extrair(inicio, marcador.start())
        inicio = marcador.end()
    yield from extrair(inicio, limite)


def perguntas(texto):
    return [pergunta for _, _, pergunta in intervalos_perguntas(texto)]


def ficha_compacta(meta):
    percurso = meta.get("percurso")
    return isinstance(percurso, dict) and percurso.get("versao") == 2


def estado_compacto(meta, nome):
    p = meta["percurso"]
    registro = dict(id=p["ficha"], arquivo=nome, pergunta=meta["conceito"],
                    modelo=meta["modelo-hipoteses"], posicoes=p["posicoes"],
                    metodo=p["selecao"], ordem=p.get("ordem", 1))
    return dict(id=p["busca"], consulta=p["consulta"], pergunta=registro["pergunta"],
                busca=p["metodo"], modalidade=p["modalidade"], natureza=p["natureza"],
                provedor=meta["provedor-embedding"], embedding=meta["modelo-embedding"],
                modelo=registro["modelo"], gerador=meta["provedor-hipoteses"],
                limite=p["limite"], integrais=p["integrais"], multivetores=p["multivetores"],
                selecionados=p["posicoes"], origem=p["origem"], total=p["total"],
                verificados=p["verificados"], fichas=[registro], compacta=True)


class Arquivo:
    def __init__(self, base=None, db=None):
        self.destino = base or REPO_ROOT / "fichas" / "farejadas"
        self.base = self.destino / "temp"
        self.db = db or f.DB_PADRAO
        self._pacotes = {}

    def pasta(self, uid):
        if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{12}", uid):
            raise ValueError("Identificador de busca inválido")
        return self.base / uid

    def historico(self):
        estados = {}
        for path in self.destino.glob("farejada-*.md"):
            try:
                texto = path.read_text(encoding="utf-8")
                meta, _ = f.extrair_frontmatter(texto)
                if ficha_compacta(meta):
                    estado = estado_compacto(meta, path.name)
                else:
                    estado = snapshot(texto)["estado"]
                uid = estado["id"]
                self.pasta(uid)
                anterior = estados.get(uid)
                if anterior:
                    registros = {r["id"]: r for r in anterior["fichas"] + estado["fichas"]}
                    fichas = sorted(registros.values(), key=lambda r: (r.get("ordem", 0), r["id"]))
                    if fichas[-1]["id"] != estado["fichas"][-1]["id"]:
                        estado = anterior
                    estado["fichas"] = fichas
                estados[uid] = estado
            except (OSError, KeyError, ValueError, TypeError):
                continue
        for path in sorted(self.base.glob("*/estado.json"), reverse=True):
            try:
                estado = ler(path)
                if self.pasta(estado["id"]) == path.parent:
                    estados[estado["id"]] = estado
            except (OSError, KeyError, ValueError, TypeError):
                continue
        yield from (estados[k] for k in sorted(estados, reverse=True))

    def antigas(self):
        return [p for p in sorted(self.destino.glob("*.md"), reverse=True)
                if MARCA not in (texto := p.read_text(encoding="utf-8"))
                and not ficha_compacta(f.extrair_frontmatter(texto)[0])]

    def abrir(self, uid):
        pasta = self.pasta(uid)
        if not (pasta / "estado.json").exists():
            estado = next((e for e in self.historico() if e["id"] == uid), None)
            if estado and estado.get("compacta"):
                return estado, []
            for path in self.destino.glob("farejada-*.md"):
                try:
                    dados = snapshot(path.read_text(encoding="utf-8"))
                    if dados["estado"]["id"] == uid:
                        self._pacotes[uid] = dados["pacote"]
                        return estado, f.para_leitura(dados["pacote"]["resultados"], REPO_ROOT)
                except (OSError, KeyError, ValueError, TypeError):
                    continue
            raise ValueError("Investigação não encontrada.")
        pacote = ler(pasta / "busca.json")
        self._pacotes[uid] = pacote
        return ler(pasta / "estado.json"), f.para_leitura(pacote["resultados"], REPO_ROOT)

    def salvar(self, estado):
        pasta = self.materializar(estado["id"])
        gravar(pasta / "estado.json", estado)

    def materializar(self, uid):
        pasta = self.pasta(uid)
        pasta.mkdir(parents=True, exist_ok=True)
        if not (pasta / "busca.json").exists():
            gravar(pasta / "busca.json", self._pacotes[uid])
        return pasta

    def buscar(self, consulta, busca, provedor="ollama", limite=30,
               origem=None, multivetores=False, cancelar=None, escala="passagens",
               passagens_por_documento=5):
        consulta = consulta.strip()
        if not consulta or limite < 1:
            raise ValueError("Indique uma pergunta e um limite positivo.")
        if escala not in ("passagens", "documentos"):
            raise ValueError("Escala de pesquisa inválida.")
        if escala == "documentos" and not 1 <= passagens_por_documento <= 500:
            raise ValueError("Use entre 1 e 500 passagens por documento.")
        metodos = metodos_busca(busca)
        if busca == "hibrida":
            metodos = ["palavras", "conceitual", "hibrida"]
        if provedor != "ollama":
            raise ValueError("A busca do Farejar utiliza BGE-M3 local via Ollama.")
        modelo = modelo_embedding_padrao(provedor)
        args = Namespace(
            consulta=consulta, escala=escala, passagens_por_documento=passagens_por_documento,
            busca="hibrida" if "hibrida" in metodos or len(metodos) > 1 or multivetores else busca,
            db=self.db,
            raiz=REPO_ROOT,
            provedor_embedding=provedor,
            embedding=modelo,
            limite=max(limite, 150) if multivetores else limite,
            documentais_dir=REPO_ROOT / f.EMBEDDINGS_DOCUMENTAIS_DIR_PADRAO,
        )
        modos = f.buscar_por_modo(args, consulta)
        if cancelar and cancelar.is_set():
            raise ValueError("Busca cancelada.")
        erro_multi = None
        resumo_multi = None
        reranqueados = []
        if multivetores:
            from multivetores_farejar import reranquear
            candidatos = {k: v[:100 if k == "palavras" else 150] for k, v in modos.items()}
            try:
                corte = sum(map(len, candidatos.values())) if escala == "documentos" else limite
                reranqueados, resumo_multi = reranquear(consulta, candidatos, REPO_ROOT, corte, cancelar)
                if escala == "documentos":
                    reranqueados = list(limitar_janelas(reranqueados, limite, passagens_por_documento))
            except (RuntimeError, OSError, ValueError, KeyError) as erro:
                erro_multi = str(erro)
            metodos.append("multivetores")
        if cancelar and cancelar.is_set():
            raise ValueError("Busca cancelada.")
        modos_amplos = modos
        if escala == "passagens":
            modos = {k: v[:limite] for k, v in modos.items()}
        semanticos = {k: v for k, v in modos.items() if k.startswith("conceitual")}
        lexicais = {k: v for k, v in modos.items() if k == "palavras"}
        itens = []
        for metodo in metodos:
            if metodo == "multivetores":
                for pos, r in enumerate(reranqueados, 1):
                    ranking = {}
                    for canal, origem_pos in r["multivetores"]["origens"].items():
                        original = (modos_amplos[canal][origem_pos - 1]
                                    if origem_pos <= len(modos_amplos.get(canal, [])) else None)
                        if original is None:
                            continue
                        ranking[canal] = dict(posicao=origem_pos, score=original.get("score"),
                            metrica=("BM25" if canal == "palavras" and "score_bm25" in original
                                     else "ordem SQL" if canal == "palavras" else "cosseno"),
                            valor=original.get("score_bm25") if canal == "palavras" else original.get("score"))
                        if canal == "palavras":
                            ranking[canal].update(recuperacao=original.get("recuperacao_lexical", "fts_legado"),
                                                  motivo_fallback=original.get("motivo_fallback"))
                    itens.append({"posicao_metodo": pos, **r, "ranking_origem": ranking})
                continue
            canais = (lexicais if metodo == "palavras" else semanticos
                      if metodo == "conceitual" else modos)
            ordenados = f.ordenar_busca(canais, escala, limite)
            if escala == "documentos":
                itens.extend(dict(r, metodo_pesquisa=metodo) for r in
                             passagens_documentais(canais, ordenados, passagens_por_documento))
                continue
            itens.extend(dict(r, metodo_pesquisa=metodo, posicao_metodo=pos)
                         for pos, r in enumerate(ordenados, 1))
        if not itens:
            raise ValueError("Sem resultados. Confira o índice, o provedor ou os termos da busca.")
        uid = identificador()
        pasta = self.pasta(uid)
        pasta.mkdir(parents=True)
        f.guardar_busca(pasta / "busca.json", args, itens)
        self._pacotes[uid] = ler(pasta / "busca.json")
        estado = dict(
            id=uid,
            consulta=consulta,
            pergunta=consulta,
            busca=busca,
            metodos=metodos,
            natureza="originais",
            modalidade="originais",
            provedor=provedor,
            embedding=modelo,
            limite=limite, escala=escala, passagens_por_documento=passagens_por_documento,
            selecionados=[],
            fichas=[],
            origem=origem,
            total=len(itens),
            verificados=sum(map(confirmado, itens)),
            modelo=MODELO_OLLAMA_PADRAO,
            gerador="ollama",
            integrais=False,
            sem_vetores=busca != "palavras" and not any(semanticos.values()),
            multivetores=bool(multivetores),
            erro_multivetores=erro_multi,
            resumo_multivetores=resumo_multi,
        )
        self.salvar(estado)
        return estado, f.para_leitura(itens, REPO_ROOT)

    def preparar(self, estado, posicoes=None):
        ids = estado["selecionados"] if posicoes is None else posicoes
        if not ids or not estado["pergunta"].strip():
            raise ValueError("Selecione ao menos uma passagem e indique a pergunta.")
        args = Namespace(
            da_busca=self.materializar(estado["id"]) / "busca.json",
            selecionar=ids,
            pergunta=estado["pergunta"],
            db=self.db,
            raiz=REPO_ROOT,
        )
        pergunta, itens = f.retomar_busca(args)
        itens = f.preparar_passagens(itens, self._pacotes[estado["id"]]["resultados"],
                                     REPO_ROOT, estado["integrais"])
        return itens, f.pedidos_farejada(pergunta, itens)

    def gerar(self, estado, metodo=None):
        pacote = self._pacotes[estado["id"]]
        posicoes = [i for i in estado["selecionados"]
                    if metodo is None or metodo_resultado(pacote["resultados"][i - 1], estado) == metodo]
        itens, pedidos = self.preparar(estado, posicoes)
        prov, modelo = estado["gerador"], estado["modelo"].strip()
        if prov not in ("openai", "ollama") or not modelo:
            raise ValueError("Escolha o provedor e o modelo.")
        if prov == "openai":
            carregar_env_local()
        respostas = [
            f.chamar_modelo(p, prov, modelo, teto, operacao=op, leitor=True)
            for p, teto, op in zip(pedidos, (4200, 5200), ("farejar.ficha", "farejar.relacoes"))
        ]
        uid = identificador()
        pasta = self.materializar(estado["id"])
        percurso = percurso_ficha(estado, uid, posicoes, metodo)
        caminho = f.salvar_ficha_conceitual(
            estado["pergunta"], *respostas, itens, self.destino,
            modelo, modelo, prov, prov, estado["provedor"], estado["embedding"],
            percurso=percurso,
        )
        registro = dict(
            id=uid,
            arquivo=caminho.name,
            pergunta=estado["pergunta"],
            modelo=modelo,
            posicoes=percurso["posicoes"],
            metodo=metodo or "conjunta",
        )
        estado["fichas"].append(registro)
        for nome_temp in ("estado.json", "busca.json"):
            (pasta / nome_temp).unlink(missing_ok=True)
        if not any(pasta.iterdir()):
            pasta.rmdir()
        return registro

    def gerar_separadas(self, estado):
        pacote = self._pacotes[estado["id"]]
        presentes = {metodo_resultado(pacote["resultados"][i - 1], estado)
                     for i in estado["selecionados"]}
        registros = []
        for metodo in estado.get("metodos", metodos_busca(estado["busca"])):
            if metodo in presentes:
                registros.append(self.gerar(estado, metodo))
        if not registros:
            raise ValueError("Selecione ao menos uma passagem.")
        return registros[-1]

    def documento(self, estado, registro):
        caminho = (self.destino / registro["arquivo"]).resolve()
        if caminho.parent != self.destino.resolve() or caminho.suffix != ".md":
            raise ValueError("Ficha fora da investigação")
        return caminho.read_text(encoding="utf-8")
