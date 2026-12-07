"""Regras objetivas de consistência do pacote AS-IS/TO-BE e dos fluxos BPMN.

São as checagens que não precisam de julgamento: rastreabilidade
problema→melhoria, fluxo válido e cobertura mínima de tarefas. Cada função
devolve uma lista de erros em português, escrita para o agente corrigir.
`crew.py` liga essas funções às tarefas como guardrails.
"""
import re

from .bpmn_builder import validar as validar_fluxo
from .models import AsIs, Modelagem, ModelagemAsIs, ToBe
from .padrao import sem_acento


def _norm(texto: str) -> str:
    return re.sub(r"\s+", " ", sem_acento(texto or "").casefold()).strip()


def erros_to_be(as_is: AsIs | None, to_be: ToBe) -> list[str]:
    erros: list[str] = []
    ids = [m.id for m in to_be.melhorias]
    repetidos = sorted({i for i in ids if ids.count(i) > 1})
    if repetidos:
        erros.append(f"ids de melhoria repetidos: {repetidos}.")
    if not to_be.melhorias:
        erros.append("proponha ao menos uma melhoria.")
    if as_is is not None:
        problemas = {p.id for p in as_is.problemas}
        for m in to_be.melhorias:
            if m.problema_id not in problemas:
                erros.append(f"a melhoria {m.id} resolve '{m.problema_id}', que não está nos problemas do AS-IS ({sorted(problemas)}).")
        sem_melhoria = sorted(problemas - {m.problema_id for m in to_be.melhorias})
        if sem_melhoria:
            erros.append(
                f"os problemas {sem_melhoria} não têm melhoria. Proponha uma melhoria para cada um "
                "(use a ação 'manter' com justificativa se não houver o que mudar)."
            )
    nomes = [_norm(k.nome) for k in to_be.kpis]
    if len(set(nomes)) != len(nomes):
        erros.append("há KPIs com o mesmo nome.")
    return erros


def _erros_fluxo(m: ModelagemAsIs | Modelagem, rotulo: str) -> list[str]:
    erros: list[str] = []
    try:
        validar_fluxo(m.fluxo)
    except ValueError as e:
        erros.append(f"Fluxo {rotulo} inválido: {e}")
    if not any(e.tipo == "tarefa" for e in m.fluxo):
        erros.append(f"O fluxo {rotulo} precisa conter ao menos uma tarefa.")
    return erros


def erros_modelagem_as_is(m: ModelagemAsIs) -> list[str]:
    return _erros_fluxo(m, "AS-IS")


def erros_revisao_as_is(as_is: AsIs | None, m: ModelagemAsIs) -> list[str]:
    erros = erros_modelagem_as_is(m)
    if as_is is not None and as_is.etapas and not any(e.tipo == "tarefa" for e in m.fluxo):
        erros.append("O diagnóstico AS-IS tem etapas, mas a modelagem não tem nenhuma tarefa.")
    return erros


def erros_modelagem(m: Modelagem) -> list[str]:
    return _erros_fluxo(m, "TO-BE")
