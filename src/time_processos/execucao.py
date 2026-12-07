"""Limites compartilhados pelos LLMs da execução, antes de cada chamada paga."""
import json
import math
import os
import time
from dataclasses import dataclass
from threading import Lock
from pathlib import Path
from typing import Any

from crewai.llms.base_llm import BaseLLM
from pydantic import Field


def inteiro(nome, padrao, minimo=1):
    valor = int(os.getenv(nome, str(padrao)))
    if valor < minimo:
        raise ValueError(f"{nome} deve ser >= {minimo}.")
    return valor


def positivo(nome, padrao):
    valor = float(os.getenv(nome, str(padrao)))
    if not math.isfinite(valor) or valor <= 0:
        raise ValueError(f"{nome} deve ser positivo e finito.")
    return valor


class LimiteExecucao(RuntimeError):
    pass


@dataclass
class Limites:
    chamadas: int = 24
    tokens: int = 500_000
    saida: int = 8_000
    segundos: int = 900
    custo: float = 10
    preco_entrada: float = 10
    preco_saida: float = 30

    @classmethod
    def ambiente(cls):
        return cls(
            chamadas=inteiro("TIME_PROCESSOS_MAX_CALLS", 24),
            tokens=inteiro("TIME_PROCESSOS_MAX_TOKENS", 500_000),
            saida=inteiro("TIME_PROCESSOS_MAX_OUTPUT_TOKENS", 8_000),
            segundos=inteiro("TIME_PROCESSOS_TIMEOUT", 900),
            custo=positivo("TIME_PROCESSOS_MAX_COST_USD", 10),
            preco_entrada=positivo("TIME_PROCESSOS_INPUT_USD_MTOK", 10),
            preco_saida=positivo("TIME_PROCESSOS_OUTPUT_USD_MTOK", 30),
        )


class Orcamento:
    """Reserva conservadora: bytes UTF-8 + overhead e teto de saída por chamada.

    Não reembolsa falhas nem tokens não usados. Custo reservado usa os preços
    configurados (devem cobrir todos os modelos), não representa fatura medida.
    """
    def __init__(self, limites=None):
        self.limites = limites or Limites.ambiente()
        self.inicio = time.monotonic()
        self.chamadas = self.tokens = 0
        self.custo = 0.0
        self.lock = Lock()
        self.registro = None
        self.arquivo = None
        self.medicoes = []

    def reservar(self, messages, tools=None, schema=None):
        entrada = len(json.dumps([messages, tools, schema], ensure_ascii=False, default=str).encode("utf-8")) + 4096
        saida = self.limites.saida
        custo = (entrada * self.limites.preco_entrada + saida * self.limites.preco_saida) / 1_000_000
        with self.lock:
            if time.monotonic() - self.inicio >= self.limites.segundos:
                raise LimiteExecucao("Prazo da execução esgotado.")
            if (self.chamadas + 1 > self.limites.chamadas or self.tokens + entrada + saida > self.limites.tokens
                    or self.custo + custo > self.limites.custo):
                raise LimiteExecucao("Orçamento de chamadas/tokens/custo esgotado; revisão humana necessária.")
            if self.registro:
                self.registro.aguardar_modelo(self.inicio + self.limites.segundos)
            self.chamadas += 1
            self.tokens += entrada + saida
            self.custo += custo
            if self.arquivo:
                caminho = Path(self.arquivo)
                temporario = caminho.with_suffix(".tmp")
                temporario.write_text(json.dumps(self.resumo(), indent=2), encoding="utf-8")
                temporario.replace(caminho)
            if self.registro:
                with self.registro.tx() as db:
                    self.registro.evento(db, getattr(self, "run_id", None), "orcamento_reservado", self.resumo())

    def resumo(self):
        return {"chamadas": self.chamadas, "tokens_reservados": self.tokens,
                "custo_reservado_usd": round(self.custo, 6), "segundos": time.monotonic() - self.inicio,
                "uso_informado_provedor": {
                    "chamadas_com_medicao": sum(m["uso"] is not None for m in self.medicoes),
                    "chamadas_sem_medicao": sum(m["uso"] is None for m in self.medicoes),
                    "prompt_tokens": sum((m["uso"] or {}).get("prompt_tokens", 0) for m in self.medicoes),
                    "completion_tokens": sum((m["uso"] or {}).get("completion_tokens", 0) for m in self.medicoes),
                    "total_tokens": sum((m["uso"] or {}).get("total_tokens", 0) for m in self.medicoes),
                }}

    def medir(self, dados):
        self.medicoes.append(dados)
        if self.arquivo:
            caminho = Path(self.arquivo)
            with (caminho.parent / "chamadas_llm.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(dados, ensure_ascii=False) + "\n")
            caminho.write_text(json.dumps(self.resumo(), indent=2), encoding="utf-8")


class LLMControlado(BaseLLM):
    interno: Any = Field(exclude=True, repr=False)
    orcamento: Any = Field(exclude=True, repr=False)

    def call(self, messages, tools=None, callbacks=None, available_functions=None,
             from_task=None, from_agent=None, response_model=None):
        schema = response_model.model_json_schema() if response_model else None
        self.orcamento.reservar(messages, tools, schema)
        self.interno.stop = self.stop
        def uso():
            obter = getattr(self.interno, "get_token_usage_summary", None)
            return obter().model_dump() if obter else {}
        antes = uso()
        erro = None
        uso_excecao = None
        try:
            return self.interno.call(messages, tools=tools, callbacks=callbacks,
                                     available_functions=available_functions, from_task=from_task,
                                     from_agent=from_agent, response_model=response_model)
        except BaseException as e:
            erro = type(e).__name__
            # O SDK pode lançar LengthFinishReasonError antes de o CrewAI somar
            # o usage, embora a resposta truncada já contenha consumo medido.
            medido = getattr(getattr(e, "completion", None), "usage", None)
            if medido is not None:
                valores = medido.model_dump() if hasattr(medido, "model_dump") else medido
                if isinstance(valores, dict):
                    uso_excecao = {k: valores.get(k, 0) for k in ("prompt_tokens", "completion_tokens", "total_tokens")}
            raise
        finally:
            depois = uso()
            delta = {k: depois.get(k, 0) - antes.get(k, 0) for k in
                     ("prompt_tokens", "completion_tokens", "total_tokens", "successful_requests", "cached_prompt_tokens")}
            informado = delta if delta["successful_requests"] > 0 or delta["total_tokens"] > 0 else uso_excecao
            from .governanca import digest
            self.orcamento.medir({
                "run_id": getattr(self.orcamento, "run_id", None), "chamada": self.orcamento.chamadas,
                "tarefa": getattr(from_task, "name", None), "modelo": self.model,
                "hash_entrada": digest(json.dumps(messages, ensure_ascii=False, default=str)),
                "uso": informado,
                "origem_uso": "contador_provedor" if informado is delta else ("excecao_provedor" if informado else None),
                "erro": erro,
            })

    def supports_function_calling(self):
        return self.interno.supports_function_calling()

    def supports_stop_words(self):
        return self.interno.supports_stop_words()

    def get_context_window_size(self):
        return self.interno.get_context_window_size()
