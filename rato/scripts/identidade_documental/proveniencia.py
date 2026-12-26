"""Proveniência leitura -> fonte, com dois níveis distintos.

relacao_nivel (a leitura deriva deste estado da fonte?)
  confirmada   hash da fonte registado na geração coincide com o estado;
  provavel     sem hash registado; a sequência palavras-por-chunk é reproduzida
               a partir de um único estado identificado (>= MIN_PARTES partes);
  desconhecida nenhuma das anteriores; ambigua: vários estados possíveis.

ancora_nivel (que trecho da fonte corresponde à parte N da leitura?)
  confirmada   relação confirmada + parâmetros de segmentação registados na
               geração + reprodução exata;
  inferida     relação confirmada + reprodução com os parâmetros por omissão
               do Roer (os parâmetros não foram registados);
  provavel     relação provável (reprodução sem hash);
  desconhecida caso contrário. Âncoras não confirmadas nunca são apresentadas
               como citação precisa.

A segmentação é a função original do Roer, reutilizada sem alterações.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

MIN_PARTES = 3


@dataclass(frozen=True)
class Segmentador:
    """Segmentação usada pela geração, injetada pelo chamador.

    O pacote de identidade não importa o Roer: quem orquestra fornece a função
    original e os parâmetros por omissão, sem os alterar.
    """
    funcao: Callable[[str, int, int], list[str]]
    max_palavras: int
    sobreposicao: int


@dataclass
class EstadoFonte:
    fonte_uid: str
    sha256_corpo: str | None
    sha256_bytes: str | None = None
    corpo: str | None = None                 # texto integral do estado, se disponível
    chunks: list[str] | None = None          # ou trechos já segmentados (ex.: linha SQLite do Roer)
    origem: str = "atual"                    # atual | preservado_local
    _cache: dict = field(default_factory=dict, repr=False)

    def segmentar(self, segmentador: Segmentador, max_palavras: int, sobreposicao: int) -> list[str] | None:
        if self.corpo is None:
            return None
        chave = (max_palavras, sobreposicao)
        if chave not in self._cache:
            self._cache[chave] = segmentador.funcao(self.corpo, max_palavras, sobreposicao)
        return self._cache[chave]


def _parametros_registados(meta: dict) -> tuple[int, int] | None:
    seg = meta.get("segmentacao")
    if isinstance(seg, dict) and isinstance(seg.get("max_palavras"), int) \
            and isinstance(seg.get("sobreposicao"), int):
        return seg["max_palavras"], seg["sobreposicao"]
    return None


def _sequencia(meta: dict) -> list[int] | None:
    ppc = meta.get("palavras-por-chunk")
    if isinstance(ppc, list) and ppc and all(type(x) is int for x in ppc):
        return ppc
    return None


def _reproduz(estado: EstadoFonte, ppc: list[int], params: tuple[int, int], seg: Segmentador) -> list[str] | None:
    chunks = estado.chunks if estado.chunks is not None else estado.segmentar(seg, *params)
    if chunks is not None and [len(c.split()) for c in chunks] == ppc:
        return chunks
    return None


def avaliar_leitura(meta: dict, estados: list[EstadoFonte], segmentador: Segmentador) -> dict:
    """Avalia a relação de uma leitura com os estados candidatos da fonte."""
    ppc = _sequencia(meta)
    params_reg = _parametros_registados(meta)
    params = params_reg or (segmentador.max_palavras, segmentador.sobreposicao)
    hash_corpo = meta.get("fonte-conteudo-sha256")
    hash_bytes = meta.get("fonte-sha256")

    por_hash = [e for e in estados
                if (hash_corpo and e.sha256_corpo == hash_corpo)
                or (hash_bytes and e.sha256_bytes == hash_bytes)]
    resultado = {"relacao_nivel": "desconhecida", "ancora_nivel": "desconhecida",
                 "fonte_uid": None, "estado_sha256": None, "origem_estado": None,
                 "parametros": None, "evidencia": []}

    if por_hash:
        uids = {e.fonte_uid for e in por_hash}
        if len(uids) > 1:
            resultado.update(relacao_nivel="ambigua", evidencia=["hash registado coincide com vários objetos"])
            return resultado
        e = por_hash[0]
        resultado.update(relacao_nivel="confirmada", fonte_uid=e.fonte_uid, estado_sha256=e.sha256_corpo,
                         origem_estado=e.origem, evidencia=["hash da fonte registado na geração"])
        if ppc and _reproduz(e, ppc, params, segmentador):
            resultado.update(ancora_nivel="confirmada" if params_reg else "inferida",
                             parametros=list(params))
            resultado["evidencia"].append(
                "segmentação registada reproduzida" if params_reg
                else "palavras-por-chunk reproduzida com parâmetros por omissão")
        return resultado

    if hash_corpo or hash_bytes:
        resultado["evidencia"].append("hash registado não coincide com nenhum estado conhecido")
    if not ppc or len(ppc) < MIN_PARTES:
        resultado["evidencia"].append("sequência palavras-por-chunk ausente ou curta demais")
        return resultado
    reproduzidos = [e for e in estados if _reproduz(e, ppc, params, segmentador)]
    uids = {e.fonte_uid for e in reproduzidos}
    shas = {e.sha256_corpo for e in reproduzidos}
    if len(uids) == 1 and len(shas) == 1:
        e = reproduzidos[0]
        resultado.update(relacao_nivel="provavel", ancora_nivel="provavel", fonte_uid=e.fonte_uid,
                         estado_sha256=e.sha256_corpo, origem_estado=e.origem, parametros=list(params))
        resultado["evidencia"].append("palavras-por-chunk reproduzida sem hash registado")
    elif reproduzidos:
        resultado.update(relacao_nivel="ambigua",
                         evidencia=resultado["evidencia"] + ["reprodução em vários estados/objetos"])
    return resultado


def trecho_ancorado(relacao: dict, estado: EstadoFonte, parte: int, segmentador: Segmentador) -> dict:
    """Devolve o trecho correspondente à parte N, com a natureza da âncora explícita."""
    if relacao.get("ancora_nivel") in (None, "desconhecida") or relacao.get("parametros") is None:
        return {"disponivel": False, "motivo": "âncora desconhecida"}
    chunks = estado.chunks if estado.chunks is not None else estado.segmentar(segmentador, *relacao["parametros"])
    if not chunks or not 1 <= parte <= len(chunks):
        return {"disponivel": False, "motivo": "parte fora do estado"}
    return {
        "disponivel": True,
        "texto": chunks[parte - 1],
        "precisa": relacao["ancora_nivel"] == "confirmada",
        "aviso": None if relacao["ancora_nivel"] == "confirmada"
        else f"âncora {relacao['ancora_nivel']}: região aproximada, não citação verificada",
    }
