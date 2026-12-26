"""Processo local isolado para MaxSim. Recebe JSON por stdin e grava a saída indicada."""
import fcntl
import hashlib
import json
import os
import re
import sys
import time
from importlib.metadata import version
from pathlib import Path

os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                  TOKENIZERS_PARALLELISM="false", OMP_NUM_THREADS="3",
                  OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")

STOP = set("a o as os de da do das dos e em por para na no nos nas com que se como "
           "um uma entre the a an of in at to on for and or with by from".split())
CACHE_BYTES = 512 * 1024 * 1024


def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def podar_cache(cache):
    arquivos = sorted((p for p in cache.glob("*.npy")
                       if re.fullmatch(r"[a-f0-9]{64}\.npy", p.name)),
                      key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in arquivos)
    for p in arquivos:
        if total <= CACHE_BYTES:
            break
        tamanho = p.stat().st_size
        p.unlink()
        total -= tamanho


def executar(pedido):
    import numpy as np
    import torch
    from FlagEmbedding import BGEM3FlagModel

    inicio = time.monotonic()
    torch.set_num_threads(3)
    modelo = Path(pedido["modelo"])
    cache = Path(pedido["cache"])
    cache.mkdir(parents=True, exist_ok=True)
    # Uma execução por vez limita o uso simultâneo de memória e o acesso ao cache.
    with (cache / "motor.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        podar_cache(cache)
        arquivos = {}
        for nome in ("pytorch_model.bin", "model.safetensors", "colbert_linear.pt"):
            p = modelo / nome
            if p.exists():
                st = p.stat()
                arquivos[nome] = [st.st_size, st.st_mtime_ns]
        assinatura = dict(modelo=str(modelo.resolve()), arquivos=arquivos,
                          tokenizador=digest((modelo / "tokenizer.json").read_text()),
                          flag=version("FlagEmbedding"), torch=version("torch"),
                          transformers=version("transformers"), limite=pedido["max_length"],
                          precisao="float32", dispositivo="cpu", normalizacao=True,
                          texto="literal-v1")
        chave = digest(json.dumps(assinatura, sort_keys=True))
        m = BGEM3FlagModel(str(modelo), devices="cpu", use_fp16=False, normalize_embeddings=True)
        limite = pedido["max_length"]

        def offsets(texto):
            full = m.tokenizer(texto, truncation=False)["input_ids"]
            z = m.tokenizer(texto, truncation=True, max_length=limite,
                            return_offsets_mapping=True, return_special_tokens_mask=True)
            return list(zip(z["offset_mapping"], z["special_tokens_mask"]))[1:], len(full) > limite

        def codificar(textos):
            out = m.encode(textos, batch_size=4, max_length=limite, return_dense=False,
                           return_sparse=False, return_colbert_vecs=True)["colbert_vecs"]
            if len(out) != len(textos):
                raise ValueError("Número de vetores inesperado")
            return [np.asarray(v, dtype="float32") for v in out]

        q = codificar([pedido["consulta"]])[0]
        qo, qtrunc = offsets(pedido["consulta"])
        if len(q) != len(qo):
            raise ValueError("Tokenização da consulta incompatível")

        def palavra(texto, span):
            a, b = span
            for p in re.finditer(r"[^\W_]+(?:[-’'][^\W_]+)*", texto, re.UNICODE):
                if p.start() < b and p.end() > a:
                    return (p.start(), p.end(), p.group())
            return None

        resultados = []
        textos = list(pedido["textos"].items())
        for n in range(0, len(textos), 4):
            lote = textos[n:n+4]
            vetores, novos = {}, []
            for ident, texto in lote:
                arquivo = cache / (digest(chave + ":" + texto) + ".npy")
                if arquivo.exists():
                    try:
                        vetores[ident] = np.load(arquivo, allow_pickle=False)
                        os.utime(arquivo, None)
                        continue
                    except (ValueError, OSError):
                        pass
                novos.append((ident, texto, arquivo))
            if novos:
                for (ident, _, arquivo), v in zip(novos, codificar([x[1] for x in novos])):
                    vetores[ident] = v
                    tmp = arquivo.with_suffix(".tmp")
                    with tmp.open("wb") as stream:
                        np.save(stream, v, allow_pickle=False)
                    tmp.replace(arquivo)
                podar_cache(cache)
            for ident, texto in lote:
                d = vetores[ident]
                do, dtrunc = offsets(texto)
                if len(d) != len(do) or d.ndim != 2 or d.shape[1] != q.shape[1]:
                    raise ValueError("Tokenização da passagem incompatível")
                if not np.isfinite(d).all() or not np.allclose(np.linalg.norm(d, axis=1), 1, atol=2e-5):
                    raise ValueError("Vetores inválidos")
                matriz = q @ d.T
                indices = matriz.argmax(axis=1)
                maximos = matriz[np.arange(len(q)), indices]
                score = float(maximos.mean())
                resultados.append((score, ident, texto, do, indices, maximos, dtrunc))

        ranking = []
        for score, ident, texto, do, indices, maximos, trunc in sorted(
                resultados, key=lambda x: (-x[0], x[1]))[:pedido["limite"]]:
            pares = {}
            for i, j in enumerate(indices):
                if qo[i][1] or do[j][1]:
                    continue
                a, b = palavra(pedido["consulta"], qo[i][0]), palavra(texto, do[j][0])
                if not a or not b or a[2].casefold() in STOP or b[2].casefold() in STOP:
                    continue
                par = pares.setdefault((a[0], b[0]), dict(consulta=a[2], passagem=b[2],
                                                          inicio=b[0], fim=b[1], valores=[]))
                par["valores"].append(float(maximos[i]))
            alinhamentos = sorted(
                (dict(consulta=p["consulta"], passagem=p["passagem"], inicio=p["inicio"],
                      fim=p["fim"], score=sum(p["valores"])/len(p["valores"]))
                 for p in pares.values()), key=lambda x: -x["score"])[:8]
            ranking.append(dict(id=ident, score=score, alinhamentos=alinhamentos,
                                truncado=bool(trunc or qtrunc)))

        return dict(ranking=ranking, assinatura=assinatura, segundos=time.monotonic()-inicio)


if __name__ == "__main__":
    resultado = executar(json.load(sys.stdin))
    Path(sys.argv[1]).write_text(json.dumps(resultado, ensure_ascii=False, allow_nan=False),
                                 encoding="utf-8")
