"""Memória local do Digerir. Nunca escreve no índice ou nas fontes."""
from __future__ import annotations

import json
import os
import re
import subprocess
import unicodedata
from threading import Thread
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from banco_rato import abrir_indice_leitura
from config_rato import REPO_ROOT, SAIDA_DIGERIR, SQLITE_BUSCA_PADRAO, configuracao_github
from documentos_rato import bloquear_arquivo, extrair_frontmatter, gravar_json_documental, gravar_texto, montar_markdown
from identidade_documental.registro import Registro

MEMORIA = REPO_ROOT / ".rato" / "percurso"
_SALA = configuracao_github().get("sala", {})
SALA = _SALA.get("repositorio", "")
NUMERO_SALA = _SALA.get("numero")
ISSUE = f"https://github.com/{SALA}/issues/{NUMERO_SALA}" if SALA else ""
PASTAS = {"fichas-finais": "Roer", "farejadas": "Farejar", "conceitos": "Conceito",
          "costuras": "Costura", "digestoes": "Digestão", "escavacoes": "Escavação",
          "relacoes": "Relação"}


@dataclass(frozen=True)
class Evento:
    id: str
    dia: str
    tipo: str
    titulo: str
    referencia: str
    evidencia: str
    autoria: str
    texto: str = ""
    consulta: str = ""
    vinculos: tuple = ()

    def ler(self):
        if self.texto:
            return self.texto
        path = Path(self.referencia)
        if not path.is_file() or path.is_symlink():
            return "Arquivo indisponível."
        return path.read_text(encoding="utf-8").split("<!-- farejar-snapshot-v1")[0]


def dia(valor):
    s = str(valor or "")
    for formato in ("%Y-%m-%d", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s[:8 if formato == "%Y%m%d" else 10], formato).date().isoformat()
        except ValueError:
            pass
    return ""


def nome_arquivo(s):
    # O macOS pode devolver o mesmo nome em formas Unicode diferentes.
    return unicodedata.normalize("NFC", s)


def normalizar(s):
    return "".join(c for c in unicodedata.normalize("NFD", s.casefold()) if not unicodedata.combining(c))


def preservar_datas(raiz=REPO_ROOT, memoria=MEMORIA):
    """Guardar a primeira evidência do SQLite por documento, antes da reconstrução."""
    destino = memoria / "datas.json"
    dados = json.loads(destino.read_text()) if destino.exists() else {}
    registro = Registro.carregar(raiz / "proveniencia/identidades/registro.jsonl")
    atuais = {nome_arquivo(d["localizacao"]["caminho"]): d["doc_uid"] for d in registro
              if d["localizacao"]["estado"] == "presente"}
    with closing(abrir_indice_leitura(raiz / SQLITE_BUSCA_PADRAO)) as db:
        for r in db.execute("""SELECT caminho, titulo, rato_id, criado_em, d.atualizado_em
                              FROM documentos d LEFT JOIN obras o ON o.id=d.obra_id
                              WHERE caminho LIKE 'textos-limpos/%'"""):
            uid = atuais.get(nome_arquivo(r["caminho"]))
            if uid:
                dados.setdefault(uid, dict(r))
    gravar_json_documental(destino, dados)
    return len(dados)


def biblioteca(raiz, memoria):
    arquivo = memoria / "datas.json"
    datas = json.loads(arquivo.read_text()) if arquivo.exists() else {}
    for d in Registro.carregar(raiz / "proveniencia/identidades/registro.jsonl"):
        entradas = [o["desde"] for o in d["ocorrencias"] if o["caminho"].startswith("textos-limpos/")]
        if not entradas:
            continue
        uid = d["doc_uid"]
        caminho = d["localizacao"]["caminho"] or d["ocorrencias"][-1]["caminho"]
        if not (raiz / caminho).resolve().is_relative_to((raiz / "textos-limpos").resolve()):
            continue
        info = datas.get(uid, {})
        primeira = min(entradas)
        eventos = [("Registro", primeira, "Primeira observação em textos-limpos")]
        if info.get("criado_em"):
            eventos.append(("Obra", info["criado_em"], "Criação no SQLite, data de incorporação incerta"))
        eventos.extend(("Aprovação", a["em"], a.get("evidencia", "Registro documental"))
                       for a in d["aprovacoes"])
        estado = d["localizacao"]["estado"]
        for tipo, data, origem in eventos:
            if estado != "presente":
                origem += " · indisponível"
            yield Evento(f"{uid}:{tipo}:{data}", dia(data), tipo, info.get("titulo") or Path(caminho).stem,
                         str(raiz / caminho), f"{origem} · {data} · {uid}", "Arrumar",
                         texto="" if estado == "presente" else "Fonte indisponível.", vinculos=(uid,))


def importar_sala(comentarios, memoria=MEMORIA):
    """Uma versão por alteração. A autoria da conta não identifica a voz do texto."""
    if not ISSUE:
        raise ValueError("Sala GitHub não configurada.")
    arquivo = memoria / "sala.json"
    historico = json.loads(arquivo.read_text()) if arquivo.exists() else {}
    novos = 0
    for c in comentarios:
        chave = str(int(c["id"]))
        url = c.get("html_url") or c["url"]
        if url != f"{ISSUE}#issuecomment-{chave}" or not dia(c["created_at"]):
            raise ValueError("Comentário fora da sala ou sem data válida")
        versao = dict(id=chave, conta=c["user"]["login"], texto=c["body"], url=url,
                      publicado=c["created_at"], atualizado=c["updated_at"])
        lista = historico.setdefault(chave, [])
        if versao not in lista:
            lista.append(versao)
            lista.sort(key=lambda v: v["atualizado"])
            novos += 1
    if novos:
        gravar_json_documental(arquivo, historico)
    return novos


def repositorio_pesquisa(raiz=REPO_ROOT):
    return Path(os.environ.get("RATO_PESQUISA") or raiz.parent / "pesquisa").expanduser()


def sincronizar_pesquisa(repo):
    """Só avança main para origin/main, sem publicar ou descartar edições."""
    if not (repo / ".git").exists():
        raise FileNotFoundError(repo)

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, timeout=45,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0",
                                   "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10"},
                              capture_output=True, text=True).stdout.strip()

    if git("symbolic-ref", "--short", "HEAD") != "main":
        return "outra branch"
    git("fetch", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
    if git("status", "--porcelain", "--untracked-files=normal", "--", ".", ":(exclude).DS_Store"):
        return "edições locais"
    git("merge", "--ff-only", "--no-autostash", "refs/remotes/origin/main")
    return "concluída"


def atualizar_diaria(fonte, executar, memoria=MEMORIA, *, hoje=None):
    """Coordena também entradas simultâneas em processos distintos da Toca."""
    hoje = hoje or datetime.now().date().isoformat()
    controle = memoria / f"{fonte}-tentativa.txt"
    try:
        with bloquear_arquivo(memoria / f"{fonte}.lock", nao_bloqueante=True):
            if controle.exists() and controle.read_text().splitlines()[:1] == [hoje]:
                return
            gravar_texto(controle, hoje + "\niniciada")
            try:
                resultado = executar()
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
                estado = "falhou"
            else:
                estado = resultado if isinstance(resultado, str) else "concluída"
            gravar_texto(controle, hoje + "\n" + estado)
    except OSError:
        # Outra Toca já está atualizando ou a memória não aceita escrita.
        return


def iniciar_atualizacoes():
    for fonte, executar in (("sala", sincronizar_sala),
                            ("pesquisa", lambda: sincronizar_pesquisa(repositorio_pesquisa()))):
        Thread(target=atualizar_diaria, args=(fonte, executar),
               name=f"digerir-{fonte}", daemon=True).start()


def sincronizar_sala(memoria=MEMORIA):
    if not SALA:
        return 0
    saida = subprocess.run(["gh", "api", "--paginate", "--slurp",
                            f"repos/{SALA}/issues/{NUMERO_SALA}/comments?per_page=100"],
                           check=True, capture_output=True, timeout=60, text=True)
    return importar_sala([c for pagina in json.loads(saida.stdout) for c in pagina], memoria)


def sala(memoria):
    arquivo = memoria / "sala.json"
    if not arquivo.exists():
        return
    for versoes in json.loads(arquivo.read_text()).values():
        c = versoes[-1]
        titulo = c["texto"].strip().split("\n")[0].strip("# *")[:120] or "Comentário"
        yield Evento("sala:" + c["id"], dia(c["publicado"]), "Sala IA", titulo, c["url"],
                     f'GitHub · {c["publicado"]} · versão {c["atualizado"]}',
                     f'Conta {c["conta"]} · conferir assinatura e citações no texto',
                     c["texto"] or "(vazio)")


def notas(repo):
    for p in (repo / "notas").rglob("*.md"):
        if p.is_symlink() or not p.resolve().is_relative_to(repo.resolve()):
            continue
        texto = p.read_text(encoding="utf-8")
        meta, corpo = extrair_frontmatter(texto)
        declarada = re.search(r"(?im)^data:\s*(\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})", corpo[:600])
        data = dia(meta.get("data") or meta.get("date") or (declarada and declarada[1]))
        fonte = "Data declarada"
        rel = p.relative_to(repo).as_posix()
        if not data and (repo / ".git").exists():
            log = subprocess.run(["git", "-C", str(repo), "log", "--follow", "--diff-filter=A",
                                  "--format=%as", "--", rel], capture_output=True, text=True)
            data = dia(log.stdout.strip().split("\n")[-1])
            fonte = "Primeiro commit conhecido, texto atual"
        titulo = meta.get("titulo") or next((l.strip("# ") for l in corpo.splitlines() if l.strip()), p.stem)
        yield Evento("nota:" + rel, data, "Pesquisa", str(titulo)[:120], str(p),
                     fonte if data else "Sem data", str(meta.get("autor") or "Nota sem assinatura confirmada"))


def fichas(raiz):
    from investigacoes import Arquivo
    pasta = raiz / "fichas"
    estados = list(Arquivo(base=pasta / "farejadas").historico())
    for estado in estados:
        uid = estado["id"]
        yield Evento("busca:" + uid, dia(uid), "Busca", estado["consulta"], uid,
                     "Identificador da busca", "Consulta registrada",
                     f'{estado["consulta"]}\nMétodo: {estado.get("busca")}\n'
                     f'Posições selecionadas: {estado.get("selecionados", [])}', estado["consulta"])
    buscas = {nome_arquivo(f["arquivo"]): "busca:" + e["id"] for e in estados for f in e.get("fichas", [])}
    fontes = {}
    for d in Registro.carregar(raiz / "proveniencia/identidades/registro.jsonl"):
        for o in d["ocorrencias"]:
            fontes.setdefault(nome_arquivo(o["caminho"]), set()).add(d["doc_uid"])
    for diretorio, tipo in PASTAS.items():
        for p in (pasta / diretorio).glob("*.md"):
            if p.is_symlink():
                continue
            meta, _ = extrair_frontmatter(p.read_text(encoding="utf-8"))
            campo = next((k for k in ("data", "data-indexacao", "data-escavacao") if dia(meta.get(k))), "")
            data = dia(meta.get(campo))
            if not data:
                m = re.search(r"20\d\d-?\d\d-?\d\d", p.name)
                data = dia(m[0]) if m else ""
                campo = "Nome do arquivo" if data else "Sem data"
            consulta = str(meta.get("consulta") or (meta.get("percurso") or {}).get("consulta") or "")
            vinculo = buscas.get(nome_arquivo(p.name)) if tipo == "Farejar" else None
            if tipo == "Roer" and meta.get("arquivo-original"):
                candidatos = fontes.get("textos-limpos/" + nome_arquivo(str(meta["arquivo-original"])), set())
                if len(candidatos) == 1:
                    vinculo = next(iter(candidatos))
                    campo += " · vínculo pelo nome histórico, versão não verificada"
            yield Evento(str(p.relative_to(raiz)), data, tipo, str(meta.get("titulo") or consulta or p.stem),
                         str(p), campo + " · registro da ficha", "Derivado do Rato", consulta=consulta,
                         vinculos=(vinculo,) if vinculo else ())


def destino_ficha(pasta, titulo, data, uid):
    nome = re.sub(r"[^a-z0-9]+", "-", normalizar(titulo)).strip("-")[:70] or "ficha"
    return pasta / f"{datetime.fromisoformat(data):%Y-%m-%d_%H%M%S}_{nome}_{uid}.md"


def registrar(tipo, titulo, texto, eventos=(), memoria=MEMORIA, autor="Pesquisador", *, saida=None):
    if not texto.strip():
        raise ValueError("Registro vazio")
    agora = datetime.now().astimezone().isoformat(timespec="seconds")
    uid = uuid4().hex
    if tipo in {"Hipótese temporal", "Interpretação"}:
        path = destino_ficha(saida or REPO_ROOT / SAIDA_DIGERIR, titulo, agora, uid)
    else:
        path = memoria / "registros" / (uid + ".md")
    meta = dict(data=agora, tipo=tipo, titulo=titulo, autor=autor,
                vinculos=[e.id for e in eventos], referencias=[e.referencia for e in eventos])
    gravar_texto(path, montar_markdown(meta, texto))
    return path


def registros(memoria, saida=None):
    vistos = set()
    for pasta in (saida, memoria / "registros"):
        if pasta is None:
            continue
        for p in pasta.glob("*.md"):
            if p.is_symlink():
                continue
            m, _ = extrair_frontmatter(p.read_text(encoding="utf-8"))
            if not m.get("tipo") or not m.get("data"):
                continue
            sufixo = p.stem.rsplit("_", 1)[-1]
            uid = sufixo if re.fullmatch(r"[a-f0-9]{32}", sufixo) else p.stem
            if uid in vistos:
                continue
            vistos.add(uid)
            tipo = "Digestão" if m["tipo"] == "digestao" else m["tipo"]
            autor = m.get("autor") or f"{m.get('provedor', 'Rato')}/{m.get('modelo', '')}"
            yield Evento(uid, dia(m["data"]), tipo, m.get("titulo") or p.stem, str(p),
                         str(m["data"]), autor, vinculos=tuple(m.get("vinculos", [])))


def percurso(raiz=REPO_ROOT, memoria=MEMORIA, repo=None):
    repo = repo or repositorio_pesquisa(raiz)
    eventos = [*biblioteca(raiz, memoria), *notas(repo), *sala(memoria),
               *fichas(raiz), *registros(memoria, raiz / SAIDA_DIGERIR)]
    return sorted(eventos, key=lambda e: (e.dia, e.tipo, e.id), reverse=True)


def relacionados(eventos, alvo):
    chaves = {alvo.id, *alvo.vinculos}
    return [e for e in eventos if e.id != alvo.id and chaves.intersection((e.id, *e.vinculos))]


def filtrar(eventos, termo="", inicio="", fim=""):
    chave = normalizar(termo)
    return [e for e in eventos if (not inicio or e.dia >= inicio)
            and (not fim or e.dia and e.dia <= fim)
            and chave in normalizar(f"{e.tipo} {e.titulo} {e.consulta} {e.texto} {e.autoria}")]


def pedido(eventos, questao):
    from prompts_digerir import pedido_percurso
    if not eventos or len(eventos) > 12:
        raise ValueError("Selecione entre 1 e 12 registros.")
    dados = []
    for n, e in enumerate(eventos, 1):
        corpo = extrair_frontmatter(e.ler())[1].strip()
        limite = min(4500, 18000 // len(eventos))
        dados.append(dict(id=f"E{n}", titulo=e.titulo, dia=e.dia, tipo=e.tipo,
                          data=e.evidencia, autoria=e.autoria, trecho=corpo[:limite],
                          inicio_apenas=len(corpo) > limite))
    return pedido_percurso(questao, json.dumps(dados, ensure_ascii=False))


def perguntas(eventos):
    if len(eventos) == 1:
        return (f"Sobre {eventos[0].titulo}\n\nO que motivou este registro? "
                "Que questão ou palavra você gostaria de acompanhar?")
    return (f"Ao revisitar {eventos[0].titulo} junto de {eventos[-1].titulo}, "
            "o que você gostaria de retomar? O que permanece estranho ou em aberto?")


def correspondencia(eventos, memoria=MEMORIA):
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["Subject"] = "Digerir · " + " ".join(eventos[0].titulo.split())[:100]
    msg["Message-ID"] = f"<{uuid4().hex}@rato.local>"
    msg.set_content(perguntas(eventos) + "\n\n" + "\n".join(
        f"{e.dia} · {e.titulo} [{e.id}]" for e in eventos))
    destino = memoria / "rascunhos" / (msg["Message-ID"][1:33] + ".eml")
    gravar_texto(destino, msg.as_string())
    return destino
