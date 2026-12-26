"""Geração textual das farejadas e limites específicos do leitor da Toca."""
import requests

from config_rato import OLLAMA_GENERATE_URL
from inferencia_rato import ollama_gerar
from openai_responses import gerar_texto


def chamar_qwen(prompt: str, modelo: str, num_predict: int = 3200, *, leitor=False) -> str:
    opcoes = {"num_predict": num_predict, "temperature": 0.4}
    if leitor:
        opcoes["num_ctx"] = 12288
    try:
        dados = ollama_gerar(
            prompt,
            modelo,
            options=opcoes,
            **({"think": False} if leitor and modelo.startswith("qwen3") else {}),
            timeout=600,
            url=OLLAMA_GENERATE_URL,
        )
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f"ERRO ao chamar o modelo {modelo}: {exc}") from exc
    if leitor and (dados.get("done_reason") == "length" or
                   (dados.get("prompt_eval_count") or 0) >= opcoes["num_ctx"] - 1):
        raise RuntimeError("Ollama atingiu o limite. Reduza a seleção ou use excertos.")
    resposta = str(dados.get("response", "")).strip()
    if not resposta:
        raise RuntimeError(f"ERRO ao chamar o modelo {modelo}: resposta vazia")
    return resposta


def chamar_openai(prompt: str, modelo: str, num_predict: int = 3200, *,
                  operacao: str = "farejar") -> str:
    try:
        resposta = gerar_texto(prompt, modelo, num_predict, operacao=operacao,
                               teto_retentativa=min(num_predict * 2, 12000))
    except RuntimeError as erro:
        raise RuntimeError(f"ERRO ao chamar OpenAI com {modelo}: {erro}") from erro
    if not resposta.strip():
        raise RuntimeError(f"ERRO ao chamar OpenAI com {modelo}: resposta vazia")
    return resposta
