"""Saídas estruturadas da auditoria técnica independente."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class FalhaAuditoria(BaseModel):
    artefato: str
    local: str
    tipo: Literal["erro factual", "lacuna de rastreabilidade", "inconsistência interna"]
    gravidade: Literal["bloqueante", "informativa"]
    correcao_minima: str


class AuditoriaConsistencia(BaseModel):
    parecer_consistencia: Literal["aprovado", "rejeitado"]
    falhas: list[FalhaAuditoria] = Field(default_factory=list)

    @model_validator(mode="after")
    def conferir_parecer(self):
        bloqueios = any(f.gravidade == "bloqueante" for f in self.falhas)
        if (self.parecer_consistencia == "rejeitado") != bloqueios:
            raise ValueError("O parecer de consistência deve refletir as falhas bloqueantes.")
        return self


class FalhaSemantica(BaseModel):
    artefato: str
    local: str
    problema: str
    evidencia: str
    gravidade: Literal["grave", "informativa"]
    correcao_minima: str


class CorrecaoPorAgente(BaseModel):
    agente: Literal["analista_processos", "especialista_melhoria"]
    apontamentos: list[str] = Field(min_length=1)


class ParecerFinal(BaseModel):
    decisao: Literal["aprovado_para_homologacao", "rejeitado"]
    justificativa: str
    falhas_semanticas: list[FalhaSemantica] = Field(default_factory=list)
    correcoes_por_agente: list[CorrecaoPorAgente] = Field(default_factory=list)
