"""Registros documentais canônicos do Roer, independentes do cache v2."""

from datetime import date
import hashlib
import json

from contratos_roer import ESQUEMAS, VERSAO, validar_objeto
from documentos_rato import bloquear_arquivo, gravar_json


def serializar(objeto):
    return json.dumps(objeto, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(texto):
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


class RegistrosRoer:
    def __init__(self, pasta, fonte):
        self.fonte = {"caminho": str(fonte.resolve()), "sha256": hashlib.sha256(fonte.read_bytes()).hexdigest()}
        self.pasta = pasta / digest(self.fonte["caminho"]) / self.fonte["sha256"]

    def executar(self, tipo, identificador, prompt, assinatura, partes, gerar, *,
                 entradas=(), atribuiveis=None, somente_cache=False):
        from uuid import uuid4

        esquema = ESQUEMAS[tipo]
        disponiveis = set(partes) if atribuiveis is None else set(atribuiveis)
        identidade = {
            "versao_registro": 1, "versao_assinatura": 3, "formato": "json_schema",
            "contrato": {"tipo": tipo, "versao": VERSAO, "sha256": digest(serializar(esquema))},
            "fonte": self.fonte, "etapa": identificador, "pedido_sha256": digest(prompt),
            "inferência": {**assinatura, "cache_schema": 3}, "partes_fornecidas": sorted(partes),
            "partes_atribuiveis": sorted(disponiveis), "entradas": list(entradas),
        }
        destino = self.pasta / (digest(serializar(identidade)) + ".json")
        # O destino é relido depois de obter a trava por assinatura.
        with bloquear_arquivo(destino.with_suffix(".lock")):
            try:
                registro = json.loads(destino.read_text(encoding="utf-8"))
            except FileNotFoundError:
                registro = None
            if registro is not None:
                if (registro["identidade"] != identidade
                        or registro["sha256"] != digest(serializar(registro["resultado"]))
                        or validar_objeto(tipo, registro["resultado"]["texto_bruto"], set(partes), disponiveis)
                        != registro["resultado"]["objeto"]):
                    raise ValueError(f"Registro canônico incompatível ou corrompido: {identificador}")
                return registro, True
            if somente_cache:
                raise ValueError(f"Registro validado indisponível: {identificador}")
            bruto, resposta = "", {}
            try:
                bruto, resposta = gerar(prompt, esquema, assinatura["requisicao"])
                objeto = validar_objeto(tipo, bruto, set(partes), disponiveis)
            except (ValueError, RuntimeError) as erro:
                gravar_json(self.pasta / "diagnosticos" / (uuid4().hex + ".json"),
                            {"identidade": identidade, "pedido": prompt, "texto_bruto": bruto,
                             "resposta_provedor": resposta, "erro": str(erro),
                             "metadados_erro": getattr(erro, "registro", {})})
                raise
            avisos = []
            if tipo == "leitura" and len(objeto["palavras_chave"]) > 8:
                avisos.append("Mais de oito palavras-chave na leitura")
            resultado = {"objeto": objeto, "texto_bruto": bruto, "resposta_provedor": resposta,
                         "avisos": avisos, "data": date.today().isoformat()}
            registro = {"identidade": identidade, "resultado": resultado,
                        "sha256": digest(serializar(resultado))}
            gravar_json(destino, registro)
            return registro, False
