"""Workflow ativo sequencial, com auditoria independente apenas no final."""
import re
from pathlib import Path

from crewai import Crew, Process

from .execucao import inteiro
from .crew import conferir_plano


# O Engenheiro só produz o plano. O Auditor não produz AS-IS/TO-BE.
# Nenhum dos dois recebe correção de artefato: recomeçar pelo Engenheiro
# refaria o pipeline inteiro; o Auditor não corrige o que audita.
AGENTES_QUE_NAO_RECEBEM_CORRECAO = {"engenheiro_processos", "auditor_tecnico"}


def _artefatos(texto: str) -> list[str]:
    """Nomes de artefato citados em uma falha (ex.: '02_...json e 04_...json')."""
    return re.findall(r"\b\d{2}_[a-z0-9_]+\.json\b", texto)


def _chave_do_agente(equipe, agente) -> str | None:
    """Converte o Agent resolvido pelo CrewBase na chave usada no agents.yaml."""
    if isinstance(agente, str):
        return agente
    papel = getattr(agente, "role", None)
    for chave, config in getattr(equipe, "agents_config", {}).items():
        if isinstance(config, dict) and config.get("role") == papel:
            return chave
    return None


def _donos_dos_artefatos(equipe) -> dict[str, str]:
    """Mapeia o arquivo de saída de cada tarefa ao agente que a produziu."""
    donos = {}
    for config in getattr(equipe, "tasks_config", {}).values():
        arquivo = Path(str(config.get("output_file") or "")).name
        agente = _chave_do_agente(equipe, config.get("agent"))
        if arquivo and agente:
            donos[arquivo] = agente
    return donos


def _primeira_tarefa_por_agente(equipe) -> dict[str, str]:
    """Primeira tarefa de cada agente na ordem do tasks.yaml."""
    primeira = {}
    for nome, config in getattr(equipe, "tasks_config", {}).items():
        agente = _chave_do_agente(equipe, config.get("agent"))
        if agente and agente not in primeira:
            primeira[agente] = nome
    return primeira


def _instrucoes_por_agente(parecer, donos: dict[str, str]) -> dict[str, list[str]]:
    """Agrupa as falhas pelo agente que produziu o artefato apontado."""
    instrucoes: dict[str, list[str]] = {}
    for falha in parecer.falhas_semanticas:
        for arquivo in _artefatos(falha.artefato):
            agente = donos.get(arquivo)
            if agente and agente not in AGENTES_QUE_NAO_RECEBEM_CORRECAO:
                instrucoes.setdefault(agente, []).append(
                    f"[{falha.artefato} | {falha.local}] {falha.problema} "
                    f"Correção: {falha.correcao_minima}"
                )
    for correcao in parecer.correcoes_por_agente:
        if correcao.agente in AGENTES_QUE_NAO_RECEBEM_CORRECAO:
            continue
        instrucoes.setdefault(correcao.agente, []).extend(correcao.apontamentos)
    return {agente: list(dict.fromkeys(itens)) for agente, itens in instrucoes.items()}


def _rodar(agentes, tarefas, inputs, rpm):
    c = Crew(agents=agentes, tasks=tarefas, process=Process.sequential,
             max_rpm=rpm, verbose=False, task_callback=conferir_plano)
    r = c.kickoff(inputs=inputs) if inputs is not None else c.kickoff()
    return {t.name: t.pydantic for t in r.tasks_output}


def _corrigir(equipe, tarefas, parecer, descricoes, agentes, rpm):
    """Reexecuta a partir do primeiro artefato apontado, com as instruções do auditor."""
    primeira = _primeira_tarefa_por_agente(equipe)
    instrucoes = {agente: itens for agente, itens in
                  _instrucoes_por_agente(parecer, _donos_dos_artefatos(equipe)).items()
                  if agente in primeira}
    if not instrucoes:
        return None
    nomes = [t.name for t in tarefas]
    inicio = min(nomes.index(primeira[agente]) for agente in instrucoes)
    dono_da_tarefa = {nome: _chave_do_agente(equipe, config.get("agent"))
                      for nome, config in getattr(equipe, "tasks_config", {}).items()}
    # Restaura as descrições originais antes de aplicar as instruções desta rodada,
    # para que uma correção anterior não se acumule na seguinte.
    for tarefa in tarefas:
        tarefa.description = descricoes[tarefa.name]
    for tarefa in tarefas[inicio:]:
        tarefa.output = None
        itens = instrucoes.get(dono_da_tarefa.get(tarefa.name))
        if itens:
            bloco = "\nCORREÇÕES SOLICITADAS PELO AUDITOR:\n" + "\n".join(f"- {item}" for item in itens)
            tarefa.description = descricoes[tarefa.name] + bloco
    return _rodar(agentes, tarefas[inicio:], None, rpm)


def executar(equipe, inputs):
    c = equipe.crew()
    tarefas = c.tasks
    saidas = _rodar(c.agents, tarefas, inputs, c.max_rpm)
    # As descrições já estão interpoladas (pasta, processo, fontes). Guardar
    # agora evita que a correção volte a ver placeholders como "{pasta}".
    descricoes = {t.name: t.description for t in tarefas}
    for _ in range(inteiro("TIME_PROCESSOS_MAX_CORRECTION_ROUNDS", 1, 0)):
        parecer = saidas.get("emitir_parecer_final")
        if parecer is None or parecer.decisao != "rejeitado":
            break
        novas = _corrigir(equipe, tarefas, parecer, descricoes, c.agents, c.max_rpm)
        if novas is None:
            break
        saidas.update(novas)
    return saidas
