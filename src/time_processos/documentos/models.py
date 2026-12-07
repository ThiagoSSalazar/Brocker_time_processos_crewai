"""Modelos de dados que trafegam entre os agentes.

Os agentes entregam dados estruturados. O código usa esses modelos para
validar a saída, consolidar o AS-IS/TO-BE e gerar os BPMNs de forma
determinística. Não há geração de DOCX/PDF.
"""
from typing import Literal

from pydantic import BaseModel, Field

from .bpmn_builder import EtapaBpmn
from ..contratos import CONTRATO_AS_IS, CONTRATO_FLUXO

TipoProblema = Literal["gargalo", "retrabalho", "risco", "falha_controle", "dependencia_pessoa", "outro"]


class EtapaAsIs(BaseModel):
    numero: int
    etapa: str
    responsavel: str = Field(description="Cargo ou área. 'Não informado' se a fonte não disser.")
    sistema: str = Field(description="Sistema ou ferramenta usada. 'Não informado' se ausente.")
    entrada: str
    saida: str
    excecoes: str = Field(default="", description="Exceções ou desvios citados na fonte.")


class Problema(BaseModel):
    id: str = Field(description="P01, P02...")
    descricao: str
    tipo: TipoProblema
    etapas_relacionadas: str = Field(description="Números das etapas afetadas.")
    evidencia: str = Field(description="Trecho ou fato da fonte que sustenta o problema.")


class Gap(BaseModel):
    descricao: str = Field(description="Informação que falta ou ponto ambíguo na fonte.")
    pergunta: str = Field(description="Pergunta objetiva a ser feita ao dono do processo.")


class AsIs(BaseModel):
    objetivo: str
    escopo: str
    empresas_envolvidas: str = Field(description="Empresas do grupo atendidas. 'Não informado' se ausente.")
    fluxo_textual: str = Field(description="Narrativa do fluxo atual em texto corrido, na ordem real.")
    etapas: list[EtapaAsIs]
    problemas: list[Problema]
    gaps: list[Gap]


class Melhoria(BaseModel):
    id: str = Field(description="M01, M02...")
    problema_id: str = Field(description="Problema (P..) que a melhoria resolve.")
    acao: Literal["eliminar", "simplificar", "padronizar", "automatizar", "controlar", "manter"]
    descricao: str
    justificativa: str
    impacto: Literal["alto", "medio", "baixo"]
    esforco: Literal["alto", "medio", "baixo"]
    ganho_esperado: str = Field(description="Ganho qualitativo. Só use números se vierem da fonte.")
    candidata_automacao: bool = Field(description="True só se automatizar compensa mais que ajustar o processo.")


class Kpi(BaseModel):
    nome: str
    formula: str
    linha_de_base: str = Field(description="Valor atual. 'A medir' se a fonte não tiver.")
    meta: str = Field(description="'A definir com o gestor' se não houver base.")
    frequencia: str
    responsavel: str


class ToBe(BaseModel):
    melhorias: list[Melhoria]
    regras_de_negocio: list[str]
    papeis_e_controles: list[str]
    kpis: list[Kpi]
    premissas: list[str]


class EtapaFluxo(EtapaBpmn):
    """Etapa do fluxo modelado. Herda id, tipo, nome, raia e saídas (as mesmas do BPMN no LUCI)."""

    sistema: str = Field(default="", description="Sistema ou ferramenta usada na etapa. Vazio em início, fim e decisões.")
    entrada: str = Field(default="", description="O que a etapa recebe.")
    saida: str = Field(default="", description="O que a etapa entrega.")


class ModelagemAsIs(BaseModel):
    fluxo: list[EtapaBpmn] = Field(description="Fluxo atual fiel às fontes. " + CONTRATO_AS_IS)


class RevisaoAsIs(ModelagemAsIs):
    """AS-IS revisado pelo Analista antes de o Especialista propor o TO-BE."""

    ajustes_aplicados: list[str] = Field(
        default_factory=list,
        description="Correções aplicadas ao fluxo AS-IS, fundamentadas nas fontes. Não inventar fatos ausentes.",
    )


class ModelagemToBe(BaseModel):
    fluxo: list[EtapaFluxo] = Field(
        description="Fluxo TO-BE com estas regras: 1 'inicio'; 1+ 'fim'; tarefa/inicio com 1 saída; decisão com 2+ saídas "
        "(caminho principal sem condição ou 'Sim'); raia = papel responsável. " + CONTRATO_FLUXO
    )
    entradas: list[str]
    saidas: list[str]
    sistemas: list[str]
    observacoes_luci: str = Field(
        default="",
        description="O que foi publicado no LUCI e os problemas apontados (ou 'LUCI desativado').",
    )


class Modelagem(ModelagemToBe):
    """Pacote consolidado por Python, sem pedir os dois fluxos ao LLM novamente."""

    fluxo_as_is: list[EtapaFluxo] = Field(default_factory=list)


def consolidar_modelagem(base: ModelagemAsIs, futuro: ModelagemToBe) -> Modelagem:
    return Modelagem(
        **futuro.model_dump(),
        fluxo_as_is=[EtapaFluxo.model_validate(e.model_dump()) for e in base.fluxo],
    )


class PlanoEngenheiro(BaseModel):
    escopo: str
    fontes_consolidadas: list[str]
    tarefas_delegadas: list[str]
    conflitos: list[str] = Field(default_factory=list, description="Contradições de fontes que impedem afirmar o processo real.")
