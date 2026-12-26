"""Registros documentais canônicos do Roer, independentes do cache v2."""

from datetime import date
import hashlib
import json

from contratos_roer import ESQUEMAS, VERSAO, validar_objeto
from documentos_rato import bloquear_arquivo, gravar_json
from documentos_rato import extrair_frontmatter


def serializar(objeto):
    return json.dumps(objeto, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(texto):
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


class RegistrosRoer:
    def __init__(self, pasta, fonte):
        _, corpo = extrair_frontmatter(fonte.read_text(encoding="utf-8"))
        self.fonte = {"caminho": str(fonte.resolve()), "sha256": digest(corpo), "escopo": "corpo-v1"}
        self.pasta = pasta / digest(self.fonte["caminho"]) / self.fonte["sha256"]
        self.raiz_fonte = pasta / digest(self.fonte["caminho"])
        self.leituras_externas = None
        self.etapa_retomada = None
        self.orcamento_retomada = None

    def executar(self, tipo, identificador, prompt, assinatura, partes, gerar, *,
                 entradas=(), atribuiveis=None, somente_cache=False,
                 estrategia_consolidacao=None, validar_extra=None):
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
        # A ausência da chave preserva os hashes dos registros hierárquicos históricos.
        if estrategia_consolidacao is not None:
            identidade["estrategia_consolidacao"] = estrategia_consolidacao
        destino = self.pasta / (digest(serializar(identidade)) + ".json")
        def validar_registro(registro):
            resultado = registro["resultado"]
            if (registro["identidade"] != identidade
                    or registro["sha256"] != digest(serializar(resultado))
                    or validar_objeto(tipo, resultado["texto_bruto"], set(partes), disponiveis)
                    != resultado["objeto"]):
                raise ValueError(f"Registro canônico incompatível ou corrompido: {identificador}")
            if validar_extra is not None:
                validar_extra(resultado["objeto"])
            return registro, True

        # A comparação lê exclusivamente a identidade exata da leitura. Não grava
        # travas, migrações ou diagnósticos na pasta da execução de referência.
        if tipo == "leitura" and self.leituras_externas is not None:
            origem = self.leituras_externas / destino.name
            if not origem.is_file() or origem.is_symlink():
                raise ValueError(f"Leitura compatível ausente na comparação: {identificador}")
            registro = json.loads(origem.read_text(encoding="utf-8"))
            resposta = registro["resultado"]["resposta_provedor"]
            if assinatura.get("provedor") == "openai":
                completa = (resposta.get("status") == "completed" and resposta.get("error") is None
                            and resposta.get("incomplete_details") is None)
            else:
                completa = resposta.get("done_reason") == "stop" and resposta.get("done") is True
            if not completa:
                raise ValueError(f"Leitura de comparação incompleta: {identificador}")
            return validar_registro(registro)
        # O destino é relido depois de obter a trava por assinatura.
        with bloquear_arquivo(destino.with_suffix(".lock")):
            try:
                registro = json.loads(destino.read_text(encoding="utf-8"))
            except FileNotFoundError:
                registro = None
            if registro is not None:
                return validar_registro(registro)
            # Um registro antigo só é reaproveitado quando o pedido completo e os
            # parâmetros coincidem; o hash histórico do ficheiro não é reinterpretado.
            for pasta_legada in self.raiz_fonte.iterdir() if self.raiz_fonte.exists() else ():
                if not pasta_legada.is_dir():
                    continue
                identidade_legada = dict(identidade, fonte={
                    "caminho": self.fonte["caminho"], "sha256": pasta_legada.name,
                })
                legado_path = pasta_legada / (digest(serializar(identidade_legada)) + ".json")
                try:
                    legado = json.loads(legado_path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    continue
                if (legado.get("identidade") != identidade_legada
                        or legado.get("sha256") != digest(serializar(legado.get("resultado")))
                        or validar_objeto(tipo, legado["resultado"]["texto_bruto"], set(partes), disponiveis)
                        != legado["resultado"]["objeto"]):
                    raise ValueError(f"Registro legado incompatível ou corrompido: {identificador}")
                if validar_extra is not None:
                    validar_extra(legado["resultado"]["objeto"])
                registro = {"identidade": identidade, "resultado": legado["resultado"],
                            "sha256": legado["sha256"]}
                gravar_json(destino, registro)
                return registro, True
            if somente_cache:
                raise ValueError(f"Registro validado indisponível: {identificador}")
            bruto, resposta = "", {}
            try:
                bruto, resposta = gerar(prompt, esquema, assinatura["requisicao"])
                objeto = validar_objeto(tipo, bruto, set(partes), disponiveis)
                if validar_extra is not None:
                    validar_extra(objeto)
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
