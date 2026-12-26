"""Interlocução privada por comentários do GitHub. Uma rodada de consulta por execução."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
from uuid import uuid4

import digestao_temporal as dt
import percurso as p
from config_rato import REPO_ROOT, SAIDA_DIGERIR, carregar_env_local, configuracao_github
from documentos_rato import bloquear_arquivo, gravar_json_documental, gravar_texto, montar_markdown
from orcamentos_roer import MODELO_TERRA
from prompts_digerir import pedido_dialogo

_CONFIG = configuracao_github().get("dialogo", {})
REPO = _CONFIG.get("repositorio", "")
REPO_ID, CONTA, ISSUE_ID = (_CONFIG.get(k) for k in ("repo_id", "conta_id", "issue_id"))
DONO = _CONFIG.get("dono_id")
NUMERO = _CONFIG.get("numero")
URL = f"https://github.com/{REPO}/issues/{NUMERO}" if REPO else ""
MARCA = "<!-- rato-digerir:"
PASTA = p.MEMORIA / "dialogo" / str(ISSUE_ID or "nao-configurado")
LABEL = "com.rato.digerir"
FORMATO = "Use #digerir na primeira linha, depois De: AAAA-MM-DD e Até: AAAA-MM-DD (opcionais) e a questão numa nova linha."


def agora():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def inicio(texto):
    linhas = texto.strip().splitlines()
    if not linhas or linhas[0].strip().casefold() != "#digerir":
        raise ValueError(FORMATO)
    datas, pergunta = {}, []
    for linha in linhas[1:]:
        campo = re.fullmatch(r"(de|até|ate|data)\s*:\s*(.*)", linha.strip(), re.I)
        if campo and not pergunta:
            chave = "fim" if campo[1].casefold().startswith("at") else "inicio"
            valor = campo[2].strip()
            if chave in datas or not valor or p.dia(valor) != valor:
                raise ValueError(FORMATO)
            datas[chave] = valor
        elif linha.strip() or pergunta:
            pergunta.append(linha)
    questao = re.sub(r"^pergunta\s*:\s*", "", "\n".join(pergunta).strip(), flags=re.I)
    a, b = datas.get("inicio", ""), datas.get("fim", "")
    if not questao or (a and b and a > b):
        raise ValueError(FORMATO)
    dt.expressao(questao)
    return questao, a, b


def api(recurso, *, paginas=False, corpo=None):
    cmd = ["gh", "api", "--hostname", "github.com", "user" if recurso == "/user" else f"repos/{REPO}{recurso}"]
    if paginas:
        cmd.extend(["--paginate", "--slurp"])
    if corpo is not None:
        cmd.extend(["--method", "POST", "--input", "-"])
    r = subprocess.run(cmd, check=True, timeout=60, capture_output=True, text=True,
                       input=json.dumps({"body": corpo}) if corpo is not None else None,
                       env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    return json.loads(r.stdout)


class Sala:
    endpoint = f"/issues/{NUMERO}"

    def verificar(self):
        if not _CONFIG:
            raise RuntimeError("Configure .rato/configuracao/github.json antes de usar a interlocução.")
        if api("/user")["id"] != CONTA:
            raise RuntimeError("Conta GitHub inesperada.")
        repo = api("")
        if repo["id"] != REPO_ID or repo["private"] is not True or repo["owner"]["id"] != DONO:
            raise RuntimeError("Destino da interlocução inválido.")
        issue = api(self.endpoint)
        if issue["id"] != ISSUE_ID or issue["html_url"] != URL or "pull_request" in issue:
            raise RuntimeError("Issue inválida.")
        return issue["state"] == "open" and not issue["locked"]

    def ler(self):
        paginas = api(self.endpoint + "/comments?per_page=100", paginas=True)
        return [c for pagina in paginas for c in pagina if c["user"]["id"] == CONTA]

    def publicar(self, corpo):
        if not self.verificar():
            raise RuntimeError("Issue pausada.")
        return api(self.endpoint + "/comments", corpo=corpo)


def mensagem(c, texto=None):
    return dict(id=c["id"], conta=c["user"]["login"], url=c["html_url"],
                criado=c["created_at"], atualizado=c["updated_at"],
                voz="pesquisador" if texto is None else "Rato · " + MODELO_TERRA,
                texto=c["body"] if texto is None else texto)


def congelar(texto):
    questao, a, b = inicio(texto)
    evidencias = dt.recuperar(p.percurso(), questao, a, b)
    if not evidencias:
        raise ValueError("Não encontrei evidências no período. Envie outro #digerir com novos termos ou datas.")
    periodo = f"{a or 'início'} a {b or 'último registro'}"
    eventos = dt.registros_selecionados(evidencias)
    return dict(uid=uuid4().hex, questao=questao, periodo=periodo, coleta=agora(),
                dados=dt.dados_pedido(evidencias), pedido=dt.preparar(evidencias, questao, periodo),
                anexo=dt.anexo_evidencias(evidencias, periodo),
                vinculos=[e.id for e in eventos], referencias=[e.referencia for e in eventos],
                mensagens=[])


def gerar(prompt, etapa):
    from openai_responses import gerar_texto
    carregar_env_local()
    return gerar_texto(prompt, MODELO_TERRA, 5000, operacao="digerir." + etapa, teto_retentativa=10000)


def interpretar(sessao, entrada, etapa):
    if etapa == "inicial":
        prompt = sessao["pedido"]
    else:
        dados = dict(questao=sessao["questao"], periodo=sessao["periodo"], evidencias=sessao["dados"],
                     dialogo=sessao["mensagens"] + [entrada])
        prompt = pedido_dialogo(json.dumps(dados, ensure_ascii=False), etapa == "final")
    texto = gerar(prompt, etapa)
    ids = set(re.findall(r"\[E(\d+)\]", texto))
    validos = {str(i + 1) for i in range(len(sessao["dados"]))}
    if not texto.strip() or (etapa == "inicial" and not ids) or ids - validos or len(texto) > 60000:
        raise ValueError("Resposta incompleta ou sem referências válidas.")
    return texto


def ficha(sessao, saida):
    mensagens = sessao["mensagens"]
    data = mensagens[-1]["criado"]
    meta = dict(tipo="Hipótese temporal", titulo=sessao["questao"], autor=f"openai/{MODELO_TERRA}",
                data=data, periodo=sessao["periodo"], coleta=sessao["coleta"], issue=URL,
                inicio=mensagens[0]["criado"], vinculos=sessao["vinculos"],
                referencias=sessao["referencias"], comentarios=[m["id"] for m in mensagens])
    partes = ["# " + sessao["questao"], "## Abertura da investigação"]
    for i, m in enumerate(mensagens):
        if i == 1:
            partes.append("## Interpretação inicial")
        elif i == len(mensagens)-1:
            partes.append("## Consideração final")
        elif i == 2:
            partes.append("## Interlocução")
        partes.extend([f'### {m["voz"]} · [{m["criado"]}]({m["url"]})', m["texto"]])
        if m["criado"] != m["atualizado"]:
            partes.append("Versão utilizada · " + m["atualizado"])
    partes.extend(["## Nota metodológica",
                   f'Período investigado · {sessao["periodo"]}. Evidências congeladas em {sessao["coleta"]}. '
                   f'Consolidação em {data}. As datas dos comentários vêm do GitHub (UTC). '
                   "A voz indica a função na conversa. As duas vozes podem usar a mesma conta. "
                   "Edições posteriores não substituem o texto utilizado.",
                   sessao["anexo"]])
    caminho = p.destino_ficha(saida, sessao["questao"], data, sessao["uid"])
    if not caminho.exists():
        gravar_texto(caminho, montar_markdown(meta, "\n\n".join(partes)))
    return caminho


def preparar_turno(estado, c):
    texto = c["body"].strip()
    if not texto:
        return
    turno = dict(entrada=mensagem(c), etapa="aviso")
    if texto.splitlines()[0].strip().casefold() == "#digerir":
        if estado["ativa"]:
            turno["resposta"] = "Há uma conversa em curso. Envie #fichar antes de iniciar outra."
        else:
            try:
                estado["ativa"] = congelar(texto)
            except ValueError as erro:
                turno["resposta"] = str(erro)
            else:
                turno["etapa"] = "inicial"
    elif estado["ativa"]:
        turno["etapa"] = "final" if texto.casefold() == "#fichar" else "dialogo"
    elif texto.casefold() == "#fichar":
        turno["resposta"] = "Não há conversa aberta. " + FORMATO
    else:
        return
    return turno


def entregar(sala, comentarios, estado, saida):
    turno = estado["pendente"]
    entrada, etapa = turno["entrada"], turno["etapa"]
    sessao = estado["ativa"]
    resposta = turno.get("resposta")
    if not resposta:
        if etapa == "inicial":
            estado["ativa"] = None
        etapa = "aviso"
        resposta = "Não consegui concluir esta etapa. Para tentar novamente, repita o pedido em um novo comentário."
    rotulo = {"inicial": "Interpretação inicial", "dialogo": "Interlocução",
              "final": "Consideração final", "aviso": "Aviso"}[etapa]
    corpo = f"🐭 **Digerir · {rotulo}**\n\n{resposta}"
    if etapa in ("inicial", "dialogo"):
        corpo += "\n\n---\nContinue a conversa ou envie '#fichar' sozinho para concluir."
    corpo += f'\n\n{MARCA}{entrada["id"]} -->'
    # Uma interrupção após o POST pode ter deixado a resposta no GitHub.
    publicado = next((c for c in comentarios if c["body"] == corpo), None)
    if publicado is None:
        publicado = sala.publicar(corpo)
    if etapa != "aviso":
        sessao["mensagens"].extend([entrada, mensagem(publicado, resposta)])
        if etapa == "final":
            ficha(sessao, saida)
            estado["ativa"] = None
    estado["vistos"].extend([entrada["id"], publicado["id"]])
    estado["pendente"] = None


def executar(sala, pasta=PASTA, saida=REPO_ROOT / SAIDA_DIGERIR):
    with bloquear_arquivo(pasta / "exec.lock", nao_bloqueante=True):
        if not sala.verificar():
            return "pausado"
        arquivo = pasta / "estado.json"
        estado = (json.loads(arquivo.read_text()) if arquivo.exists()
                  else dict(vistos=[], ativa=None, pendente=None))
        comentarios = sala.ler()
        if estado["pendente"]:
            entregar(sala, comentarios, estado, saida)
            gravar_json_documental(arquivo, estado)
        for c in comentarios:
            if c["id"] in estado["vistos"] or MARCA in c["body"]:
                continue
            turno = preparar_turno(estado, c)
            if not turno:
                estado["vistos"].append(c["id"])
            else:
                estado["pendente"] = turno
                # Nunca repetir automaticamente uma geração cujo resultado é incerto.
                gravar_json_documental(arquivo, estado)
                if turno["etapa"] != "aviso":
                    try:
                        turno["resposta"] = interpretar(estado["ativa"], turno["entrada"], turno["etapa"])
                    except Exception as erro:
                        print("Falha na interpretação", type(erro).__name__, file=sys.stderr)
                    gravar_json_documental(arquivo, estado)
                entregar(sala, comentarios, estado, saida)
            gravar_json_documental(arquivo, estado)
        return "em diálogo" if estado["ativa"] else "aguardando"


def instalar():
    destino = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    config = dict(Label=LABEL, RunAtLoad=True, StartInterval=120, ProcessType="Background",
                  ProgramArguments=[sys.executable, "-B", str(Path(__file__).resolve()), "executar"],
                  WorkingDirectory=str(REPO_ROOT),
                  EnvironmentVariables={"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"})
    if destino.exists() and plistlib.loads(destino.read_bytes()) != config:
        raise RuntimeError("Já existe uma configuração diferente.")
    gravar_texto(destino, plistlib.dumps(config).decode())
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(destino)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("acao", choices=["verificar", "instalar", "executar"])
    acao = parser.parse_args().acao
    sala = Sala()
    if acao == "executar":
        try:
            status = executar(sala)
        except Exception as erro:
            gravar_json_documental(PASTA / "status.json", dict(data=agora(), erro=type(erro).__name__))
            raise
        gravar_json_documental(PASTA / "status.json", dict(data=agora(), estado=status))
    else:
        if not sala.verificar():
            raise RuntimeError("Issue fechada ou bloqueada.")
        print(URL, len(sala.ler()), "comentários da conta autorizada")
        if acao == "instalar":
            instalar()


if __name__ == "__main__":
    main()
