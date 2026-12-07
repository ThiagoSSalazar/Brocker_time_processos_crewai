import os
import json
from collections.abc import Callable
from typing import Any

from crewai import LLM, Agent, Crew, Process, Task
from crewai.agents.agent_builder.base_agent import BaseAgent
from crewai.project import CrewBase, agent, crew, task
from crewai.tasks.task_output import TaskOutput
from pydantic import BaseModel

from .documentos import pacote
from .auditoria_models import AuditoriaConsistencia, ParecerFinal
from .documentos.models import AsIs, ModelagemAsIs, ModelagemToBe, PlanoEngenheiro, RevisaoAsIs, ToBe
from .execucao import LLMControlado, Orcamento, inteiro
from .contratos import CONTRATO_AS_IS, CONTRATO_FLUXO
from . import rejeicoes
from .tools.sandbox_tools import ferramentas_completas, ferramentas_leitura


def _llm(modelo: str | None = None, esforco: str | None = None) -> LLM:
    """Modelo do agente: o `llm` do agents.yaml, se houver; senão TIME_PROCESSOS_MODEL; senão gpt-4o.

    `reasoning_effort` (none/low/medium/high) é a capacidade de raciocínio do modelo. A API "responses"
    do CrewAI 1.14 enviaria esse parâmetro a qualquer modelo, mas nesta versão ela não conclui a chamada
    de ferramenta quando o agente tem tools (o retorno da ferramenta vaza cru para a saída da tarefa).
    Por isso usamos a API padrão ("completions") com `reasoning_effort="none"` — e precisa ir em
    `additional_params`, não no campo `reasoning_effort` do LLM: o CrewAI só inclui esse campo no
    pedido para modelos "o1". O auditor não usa ferramentas, então pode receber
    o esforço configurado, sem mudar o comportamento dos agentes anteriores.
    """
    return LLM(model=modelo or os.getenv("TIME_PROCESSOS_MODEL", "openai/gpt-4o"),
               additional_params={"reasoning_effort": esforco if modelo == "openai/gpt-6.1-terra" and esforco == "medium" else "none"},
               max_completion_tokens=inteiro("TIME_PROCESSOS_MAX_OUTPUT_TOKENS", 8000),
               timeout=inteiro("TIME_PROCESSOS_LLM_TIMEOUT", 60), max_retries=0)


def _saida(tarefa: Task) -> BaseModel | None:
    return tarefa.output.pydantic if tarefa.output is not None else None


def _guardrail(modelo: type[BaseModel], verificar: Callable[[Any], list[str]], registrar=None) -> Callable[[TaskOutput], tuple[bool, Any]]:
    """Transforma uma regra objetiva em guardrail: havendo erro, o agente recebe a lista e refaz a saída."""

    def _g(saida: TaskOutput) -> tuple[bool, Any]:
        def recusar(erros):
            if registrar:
                registrar(saida, erros)
            return False, "Corrija estes pontos e entregue a saída completa de novo:\n- " + "\n- ".join(erros)

        obj = saida.pydantic
        # CrewAI 1.14.4 adia o parsing quando existe guardrail. Converter aqui
        # evita gastar uma chamada só para obter a saída estruturada já válida.
        if not isinstance(obj, modelo):
            try:
                raw = saida.raw.strip()
                inicio = raw.index("{")
                dados, _ = json.JSONDecoder().raw_decode(raw[inicio:])
                obj = modelo.model_validate(dados)
                saida.pydantic = obj
            except (ValueError, TypeError):
                return recusar([f"A saída precisa seguir exatamente o formato {modelo.__name__}."])
        if not isinstance(obj, modelo):
            return recusar([f"A saída precisa seguir exatamente o formato {modelo.__name__}."])
        erros = verificar(obj)
        if erros:
            return recusar(erros)
        return True, saida

    return _g


def conferir_plano(output):
    if output.name == "planejar_processamento":
        if not isinstance(output.pydantic, PlanoEngenheiro):
            raise ValueError("Plano estruturado do Engenheiro ausente; delegação bloqueada.")
        if output.pydantic.conflitos:
            raise ValueError("Conflitos de fontes exigem decisão humana: " + "; ".join(output.pydantic.conflitos))


class TarefaValidada(Task):
    def _save_file(self, result):
        # CrewAI 1.14.4 grava a variável anterior ao retry do guardrail.
        # Persistir exclusivamente o objeto que passou pela validação.
        if self.output is None or self.output.pydantic is None:
            raise ValueError("Checkpoint exige saída estruturada validada.")
        return super()._save_file(self.output.pydantic.model_dump_json(indent=2))


@CrewBase
class TimeProcessos:
    """Equipe de Processos: Engenheiro -> Analista -> Especialista -> Auditor.

    Para cada tarefa, `agents.yaml` e `tasks.yaml` definem quem faz, o contexto e o output_file.
    Aqui entram só o que o YAML não expressa: ferramentas, formato de saída (Pydantic) e guardrails.
    """

    agents: list[BaseAgent]
    tasks: list[Task]

    def _validada(self, chave, modelo, verificar, contrato="", ferramentas=None):
        config = dict(self.tasks_config[chave])  # type: ignore[index]
        config["description"] += "\n" + contrato
        opcoes = {"config": config, "output_pydantic": modelo,
                  "guardrail_max_retries": inteiro("TIME_PROCESSOS_GUARDRAIL_RETRIES", 1, 0),
                  "guardrail": None}
        if ferramentas is not None:
            opcoes["tools"] = ferramentas
        tarefa = TarefaValidada(**opcoes)
        tarefa.guardrail = _guardrail(modelo, verificar, lambda s, e: rejeicoes.registrar(
            s, e, tarefa, chave, getattr(self, "orcamento", None)))
        return tarefa

    def _agente(self, chave: str, tools: list) -> Agent:
        config = dict(self.agents_config[chave])  # type: ignore[index]
        modelo = config.pop("llm", None)
        esforco = config.pop("reasoning_effort", None)  # não é o `reasoning` do Agent (planejar antes de agir)
        if not hasattr(self, "orcamento"):
            self.orcamento = Orcamento()
        llm = LLMControlado(model=modelo or "openai/gpt-4o",
                           interno=_llm(modelo, esforco if chave == "auditor_tecnico" else None),
                           orcamento=self.orcamento)
        return Agent(config=config, llm=llm, tools=tools, verbose=False,
                     allow_delegation=False, max_iter=inteiro("TIME_PROCESSOS_MAX_ITER", 8),
                     max_retry_limit=0, max_execution_time=inteiro("TIME_PROCESSOS_AGENT_TIMEOUT", 180))

    # ---- Agentes
    @agent
    def analista_processos(self) -> Agent:
        return self._agente("analista_processos", ferramentas_completas)

    @agent
    def especialista_melhoria(self) -> Agent:
        # Sem ferramentas por padrão: as tarefas de modelagem são textuais e o
        # agente não deve gastar iterações no sandbox. A tarefa de cálculo
        # (propor_to_be) recebe as ferramentas explicitamente.
        return self._agente("especialista_melhoria", [])

    @agent
    def engenheiro_processos(self) -> Agent:
        return self._agente("engenheiro_processos", ferramentas_leitura)

    @agent
    def auditor_tecnico(self) -> Agent:
        return self._agente("auditor_tecnico", [])

    # ---- Tarefas (context e output_file vêm do tasks.yaml)
    @task
    def planejar_processamento(self) -> Task:
        return Task(config=self.tasks_config["planejar_processamento"], output_pydantic=PlanoEngenheiro)  # type: ignore[index]

    @task
    def mapear_as_is(self) -> Task:
        return Task(config=self.tasks_config["mapear_as_is"], output_pydantic=AsIs)  # type: ignore[index]

    @task
    def modelar_as_is(self) -> Task:
        return self._validada("modelar_as_is", ModelagemAsIs, pacote.erros_modelagem_as_is, CONTRATO_AS_IS)

    @task
    def revisar_as_is(self) -> Task:
        as_is = self.mapear_as_is()
        return self._validada(
            "revisar_as_is",
            RevisaoAsIs,
            lambda m: pacote.erros_revisao_as_is(_saida(as_is), m),
            CONTRATO_AS_IS,
        )

    @task
    def propor_to_be(self) -> Task:
        as_is = self.mapear_as_is()
        return self._validada("propor_to_be", ToBe, lambda to_be: pacote.erros_to_be(_saida(as_is), to_be),
                              ferramentas=ferramentas_completas)

    @task
    def modelar_to_be(self) -> Task:
        return self._validada("modelar_to_be", ModelagemToBe, pacote.erros_modelagem, CONTRATO_FLUXO)

    @task
    def auditar_consistencia_pacote(self) -> Task:
        return self._validada("auditar_consistencia_pacote", AuditoriaConsistencia,
                              lambda auditoria: [])

    @task
    def emitir_parecer_final(self) -> Task:
        auditoria = self.auditar_consistencia_pacote()

        def verificar(parecer: ParecerFinal) -> list[str]:
            consistencia = _saida(auditoria)
            if consistencia is None:
                return ["Auditoria de consistência ausente."]
            bloqueio = consistencia.parecer_consistencia == "rejeitado"
            grave = any(f.gravidade == "grave" for f in parecer.falhas_semanticas)
            if (parecer.decisao == "rejeitado") != (bloqueio or grave):
                return ["A decisão final não corresponde aos bloqueios ou falhas semânticas graves."]
            if parecer.decisao == "rejeitado" and not parecer.correcoes_por_agente:
                return ["Rejeição exige correções agrupadas por agente responsável."]
            return []

        return self._validada("emitir_parecer_final", ParecerFinal, verificar)

    @crew
    def crew(self) -> Crew:
        return Crew(
            agents=self.agents,
            tasks=self.tasks,
            process=Process.sequential,
            # Limite de requisições por minuto ao modelo (evita estourar o rate limit do provedor).
            max_rpm=int(os.getenv("TIME_PROCESSOS_MAX_RPM", "30")),
            verbose=False,
            task_callback=conferir_plano,
        )
