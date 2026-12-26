"""Pré-verificação local do orçamento de leitura, sem inferência."""

from contratos_roer import ESQUEMA_LEITURA
from registros_roer import serializar
from tokens_locais_roer import contar
import warnings


def medir_leitura(chunk, pedido, provedor, modelo, contexto, saida, *, estruturado=False):
    """Decompõe o pedido e reserva saída e margem antes de enviar ao modelo."""
    if contexto <= 0 or saida <= 0:
        raise ValueError("Contexto e orçamento de saída devem ser positivos")
    partes = {
        "chunk": chunk,
        "instrucoes_e_enquadramento": pedido.replace(chunk, "", 1),
        "esquema": serializar(ESQUEMA_LEITURA) if estruturado else "",
    }
    contagens = {nome: contar(texto, provedor, modelo) for nome, texto in partes.items()}
    # O enquadramento inclui título, numeração e delimitadores. A contagem do
    # pedido completo também captura a eventual diferença na fronteira do chunk.
    pedido_tokens, exato = contar(pedido, provedor, modelo)
    esquema_tokens = contagens["esquema"][0]
    margem = max(2048, (contexto + 9) // 10)
    enquadramento = max(0, pedido_tokens - contagens["chunk"][0] -
                       contagens["instrucoes_e_enquadramento"][0])
    total = pedido_tokens + esquema_tokens + saida + margem + (64 if exato else 0)
    return {
        "metodo": "tokenizador_nativo" if exato else "limite_bytes_utf8",
        "tokens_chunk": contagens["chunk"][0],
        "tokens_instrucoes": contagens["instrucoes_e_enquadramento"][0],
        "tokens_esquema": esquema_tokens,
        "tokens_enquadramento_adicional": enquadramento,
        "tokens_pedido_completo": pedido_tokens,
        "reserva_geracao": saida, "margem_seguranca": margem,
        "ajuste_tokenizador": 64 if exato else 0,
        "ocupacao_prevista": total, "contexto": contexto,
        "excede": total > contexto,
    }


def verificar_leitura(*args, experimental=False, **kwargs):
    medida = medir_leitura(*args, **kwargs)
    if medida["excede"]:
        if medida["metodo"] == "limite_bytes_utf8" and not experimental:
            warnings.warn("Tokenizador nativo indisponível: limite por bytes insuficiente; "
                          "execução padrão preservada", RuntimeWarning, stacklevel=2)
            return medida
        raise ValueError(
            f"Leitura excede contexto antes da inferência: {medida['ocupacao_prevista']}/"
            f"{medida['contexto']} tokens ({medida['metodo']})"
        )
    return medida
