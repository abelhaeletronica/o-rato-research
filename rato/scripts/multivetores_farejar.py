"""Reranqueamento local por BGE-M3. O processo principal não importa FlagEmbedding."""
import hashlib
import bisect
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from functools import lru_cache

from config_rato import REPO_ROOT, ficheiro_regular, pertence_ao_corpus

LAB = REPO_ROOT / "experimentos/flag-farejar"
JANELA_PALAVRAS = 200
LIMITE_TOKENS = 1024
LIMITE_SEGUNDOS = 300


def sha(texto):
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def janela_verificada(item, raiz, tamanho=JANELA_PALAVRAS, carregar=None):
    """Constrói uma janela literal centrada no intervalo verificado."""
    ev = item.get("evidencia", {})
    if ev.get("estado") != "verificado":
        return None
    if not isinstance(ev.get("caminho"), str):
        return None
    caminho = Path(ev["caminho"])
    if (caminho.is_absolute() or ".." in caminho.parts or not pertence_ao_corpus(caminho)
            or not ficheiro_regular(raiz, caminho)):
        return None
    if carregar:
        texto, hash_atual, palavras, finais = carregar(str(caminho))
    else:
        texto = (raiz / caminho).read_bytes().decode("utf-8")
        hash_atual = sha(texto)
        palavras = list(re.finditer(r"\S+", texto))
        finais = [p.end() for p in palavras]
    a, b = ev.get("inicio"), ev.get("fim")
    if type(a) is not int or type(b) is not int or not 0 <= a < b <= len(texto):
        return None
    if hash_atual != ev.get("fonte_sha256") or texto[a:b] != ev.get("texto"):
        return None
    primeiro = bisect.bisect_right(finais, a)
    ultimo = bisect.bisect_left(finais, b)
    if primeiro >= len(palavras) or palavras[primeiro].start() >= b:
        return None
    ultimo = min(ultimo, len(palavras) - 1)
    if palavras[ultimo].start() >= b:
        ultimo -= 1
    centro = (primeiro + ultimo) // 2
    inicio = max(0, min(centro - tamanho // 2, len(palavras) - tamanho))
    fim = min(len(palavras), inicio + tamanho)
    lo, hi = palavras[inicio].start(), palavras[fim-1].end()
    return dict(caminho=str(caminho), inicio=lo, fim=hi, texto=texto[lo:hi],
                fonte_sha256=ev["fonte_sha256"], doc_uid=ev.get("doc_uid"),
                linha=texto.count(chr(10), 0, lo) + 1)


def reranquear(consulta, canais, raiz, limite, cancelar=None):
    """Retorna itens originais com dados da janela usada no MaxSim."""
    candidatos = {}
    excluidos = 0
    @lru_cache(maxsize=16)
    def carregar(caminho):
        texto = (raiz / caminho).read_bytes().decode("utf-8")
        palavras = list(re.finditer(r"\S+", texto))
        return texto, sha(texto), palavras, [p.end() for p in palavras]

    for canal, itens in canais.items():
        for pos, item in enumerate(itens, 1):
            janela = janela_verificada(item, raiz, carregar=carregar)
            if not janela:
                excluidos += 1
                continue
            chave = sha(json.dumps([janela["caminho"], janela["inicio"], janela["fim"]]))
            reg = candidatos.setdefault(chave, dict(janela=janela, item=item, origens={}))
            reg["origens"].setdefault(canal, pos)
    if not candidatos:
        return [], {"excluidos": excluidos, "candidatos": 0}
    python = Path(os.environ.get("RATO_FLAG_PYTHON", str(LAB / ".venv/bin/python")))
    modelo = Path(os.environ.get("RATO_BGE_M3", str(LAB / "bge-m3")))
    if not python.is_file() or not (modelo / "colbert_linear.pt").is_file():
        raise RuntimeError("FlagEmbedding ou pesos BGE-M3 locais indisponíveis.")
    cache = raiz / ".rato/cache-multivetores"
    pedido = dict(consulta=consulta, textos={k: v["janela"]["texto"] for k, v in candidatos.items()},
                  modelo=str(modelo), cache=str(cache), limite=limite, max_length=LIMITE_TOKENS)
    with tempfile.TemporaryDirectory(prefix="rato-multivetores-") as tmp:
        saida = Path(tmp) / "resultado.json"
        log = Path(tmp) / "motor.log"
        with log.open("w+", encoding="utf-8") as stderr:
            with subprocess.Popen(
                    [str(python), "-B", str(Path(__file__).with_name("motor_multivetores.py")), str(saida)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr, text=True) as p:
                prazo = time.monotonic() + LIMITE_SEGUNDOS
                entrada = json.dumps(pedido)
                try:
                    while True:
                        if cancelar and cancelar.is_set():
                            raise RuntimeError("Multivetores cancelados.")
                        if time.monotonic() >= prazo:
                            raise RuntimeError("Multivetores excederam o tempo limite local.")
                        try:
                            p.communicate(input=entrada, timeout=min(0.5, max(0.01, prazo-time.monotonic())))
                            break
                        except subprocess.TimeoutExpired:
                            entrada = None
                except BaseException:
                    p.kill()
                    p.wait()
                    raise
                if p.returncode or not saida.exists():
                    stderr.seek(0)
                    detalhe = next(iter(reversed(stderr.read()[-2000:].strip().splitlines())), "")[:240]
                    raise RuntimeError("Motor de multivetores falhou" + (": " + detalhe if detalhe else "."))
        resultado = json.loads(saida.read_text(encoding="utf-8"))
    itens = []
    for pos, r in enumerate(resultado["ranking"], 1):
        reg = candidatos[r["id"]]
        itens.append({**reg["item"], "metodo_pesquisa": "multivetores",
                      "multivetores": dict(posicao=pos, score=r["score"], janela=reg["janela"],
                                          origens=reg["origens"], alinhamentos=r["alinhamentos"],
                                          truncado=r["truncado"])})
    return itens, dict(candidatos=len(candidatos), excluidos=excluidos,
                       segundos=resultado["segundos"], assinatura=resultado["assinatura"])
