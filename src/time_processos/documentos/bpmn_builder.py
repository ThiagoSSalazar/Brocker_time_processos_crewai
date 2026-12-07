"""Gera BPMN 2.0 com raias e BPMN-DI (layout) a partir de uma lista de etapas.

O modelo de linguagem descreve o FLUXO (etapas, raias, saídas); o XML e as coordenadas
são produzidos aqui, de forma determinística. O mesmo layout alimenta o XML enviado
ao LUCI e o arquivo .bpmn gravado localmente, então os dois nunca divergem.

Convenções de desenho:
  - a raia de cada tarefa é o papel/área responsável;
  - o fluxo marcado como `default` do gateway é o caminho principal;
  - rótulos "Sim"/"Não" nas saídas da decisão são reconhecidos.

Boas práticas de nomeação (Camunda): tarefa = verbo + objeto; decisão = pergunta; raia = papel.
"""
import re
from dataclasses import dataclass
from typing import Literal
from xml.sax.saxutils import quoteattr

from pydantic import BaseModel, Field
from ..contratos import CONTRATO_FLUXO

# Geometria (px)
LARGURA_CABECALHO_RAIA = 30
MARGEM = 40
LARGURA_COLUNA = 190
ALTURA_RAIA_MIN = 150
PASSO_VERTICAL = 110
TAMANHO = {"tarefa": (120, 80), "decisao": (50, 50), "inicio": (36, 36), "fim": (36, 36)}


class SaidaBpmn(BaseModel):
    destino: str = Field(description="id da etapa seguinte.")
    condicao: str = Field(
        default="",
        description="Rótulo da saída (ex.: 'Sim', 'Não', 'Valor acima do limite'). Vazio no caminho principal.",
    )


class EtapaBpmn(BaseModel):
    id: str = Field(description="Identificador curto e único, sem espaços (ex.: e1, e2, d1).")
    tipo: Literal["inicio", "tarefa", "decisao", "fim"]
    nome: str = Field(description="Texto exibido no elemento. Verbo no infinitivo nas tarefas; pergunta nas decisões.")
    raia: str = Field(description="Papel/área executora. Use o mesmo nome em todas as etapas do mesmo papel.")
    saidas: list[SaidaBpmn] = Field(default_factory=list, description="Vazio só em 'fim'. 2 ou mais em 'decisao'.")


def _ncname(texto: str) -> str:
    base = re.sub(r"[^A-Za-z0-9_]", "_", texto.strip()) or "x"
    return base if re.match(r"[A-Za-z_]", base) else f"_{base}"


def validar(etapas: list[EtapaBpmn]) -> None:
    """Verifica o CONTRATO_FLUXO compartilhado com produtores e revisores."""
    if not etapas:
        raise ValueError("informe ao menos uma etapa.")
    ids = [e.id for e in etapas]
    if len(set(ids)) != len(ids):
        repetidos = sorted({i for i in ids if ids.count(i) > 1})
        raise ValueError(f"ids repetidos: {repetidos}.")
    if sum(e.tipo == "inicio" for e in etapas) != 1:
        raise ValueError("deve haver exatamente um evento 'inicio'.")
    if not any(e.tipo == "fim" for e in etapas):
        raise ValueError("deve haver ao menos um evento 'fim'.")
    conhecidos = set(ids)
    for e in etapas:
        if not e.nome.strip() or not e.raia.strip():
            raise ValueError(f"a etapa '{e.id}' precisa de nome e raia.")
        if e.tipo == "fim" and e.saidas:
            raise ValueError(f"'{e.id}' é 'fim' e não pode ter saídas.")
        if e.tipo != "fim" and not e.saidas:
            raise ValueError(f"'{e.id}' ({e.tipo}) precisa de ao menos uma saída.")
        if e.tipo == "decisao" and len(e.saidas) < 2:
            raise ValueError(f"a decisão '{e.id}' precisa de 2 ou mais saídas.")
        if e.tipo in ("inicio", "tarefa") and len(e.saidas) > 1:
            raise ValueError(f"'{e.id}' ({e.tipo}) só pode ter uma saída; use uma 'decisao' para ramificar.")
        for s in e.saidas:
            if s.destino not in conhecidos:
                raise ValueError(f"'{e.id}' aponta para '{s.destino}', que não existe.")
            if s.destino == e.id:
                raise ValueError(f"'{e.id}' aponta para si mesma.")
    inicio = next(e.id for e in etapas if e.tipo == "inicio")
    mapa = {e.id: [s.destino for s in e.saidas] for e in etapas}
    visto, pilha = set(), [inicio]
    while pilha:
        atual = pilha.pop()
        if atual in visto:
            continue
        visto.add(atual)
        pilha.extend(mapa[atual])
    soltas = sorted(conhecidos - visto)
    if soltas:
        raise ValueError(f"etapas inalcançáveis a partir do início: {soltas}.")


def _niveis(etapas: list[EtapaBpmn]) -> tuple[dict[str, int], set[tuple[str, str]]]:
    """Coluna de cada etapa (caminho mais longo, sem contar os retornos) e as arestas de retorno."""
    mapa = {e.id: [s.destino for s in e.saidas] for e in etapas}
    inicio = next(e.id for e in etapas if e.tipo == "inicio")
    retornos: set[tuple[str, str]] = set()
    estado: dict[str, int] = {}  # 1 = na pilha, 2 = concluído

    def dfs(no: str) -> None:
        estado[no] = 1
        for prox in mapa[no]:
            if estado.get(prox) == 1:
                retornos.add((no, prox))
            elif prox not in estado:
                dfs(prox)
        estado[no] = 2

    import sys

    limite = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limite, 5000))
    try:
        dfs(inicio)
    finally:
        sys.setrecursionlimit(limite)

    nivel = {e.id: 0 for e in etapas}
    ordem = list(mapa)
    mudou = True
    while mudou:
        mudou = False
        for origem in ordem:
            for destino in mapa[origem]:
                if (origem, destino) in retornos:
                    continue
                if nivel[destino] < nivel[origem] + 1:
                    nivel[destino] = nivel[origem] + 1
                    mudou = True
    return nivel, retornos


@dataclass
class Layout:
    etapas: list[EtapaBpmn]
    nivel: dict[str, int]
    retornos: set[tuple[str, str]]
    raias: list[str]
    topo_raia: dict[str, int]
    altura_raia: dict[str, int]
    largura_total: int
    altura_total: int
    caixa: dict[str, tuple[int, int, int, int]]  # x, y, largura, altura
    fluxos: list[tuple[str, str, str, str, bool]]  # id, origem, destino, condição, padrão
    pontos: dict[str, list[tuple[int, int]]]  # id do fluxo -> pontos da linha
    xml_id: dict[str, str]
    padrao_de: dict[str, str]
    entrada_de: dict[str, list[str]]
    saida_de: dict[str, list[str]]


def calcular_layout(etapas: list[EtapaBpmn]) -> Layout:
    """Posições de raias, elementos e linhas. Usado pelo XML (LUCI/Camunda) e pela imagem do documento."""
    validar(etapas)
    nivel, retornos = _niveis(etapas)

    prefixo = {"inicio": "Event", "fim": "Event", "tarefa": "Activity", "decisao": "Gateway"}
    xml_id: dict[str, str] = {}
    usados: set[str] = set()
    for e in etapas:
        candidato = f"{prefixo[e.tipo]}_{_ncname(e.id)}"
        while candidato in usados:
            candidato += "_"
        usados.add(candidato)
        xml_id[e.id] = candidato

    raias: list[str] = []
    for e in etapas:
        if e.raia not in raias:
            raias.append(e.raia)

    pilhas: dict[tuple[str, int], list[str]] = {}
    for e in etapas:
        pilhas.setdefault((e.raia, nivel[e.id]), []).append(e.id)
    altura_raia = {}
    for r in raias:
        maior = max((len(v) for (rr, _), v in pilhas.items() if rr == r), default=1)
        altura_raia[r] = max(ALTURA_RAIA_MIN, maior * PASSO_VERTICAL + 30)
    topo_raia, y = {}, MARGEM
    for r in raias:
        topo_raia[r] = y
        y += altura_raia[r]
    largura_total = LARGURA_CABECALHO_RAIA + 2 * MARGEM + (max(nivel.values()) + 1) * LARGURA_COLUNA
    altura_total = y - MARGEM

    caixa: dict[str, tuple[int, int, int, int]] = {}
    for e in etapas:
        w, h = TAMANHO[e.tipo]
        pilha = pilhas[(e.raia, nivel[e.id])]
        k = pilha.index(e.id)
        centro_y = topo_raia[e.raia] + altura_raia[e.raia] / 2 + (k - (len(pilha) - 1) / 2) * PASSO_VERTICAL
        centro_x = MARGEM + LARGURA_CABECALHO_RAIA + MARGEM + nivel[e.id] * LARGURA_COLUNA + LARGURA_COLUNA / 2 - 40
        caixa[e.id] = (round(centro_x - w / 2), round(centro_y - h / 2), w, h)

    fluxos: list[tuple[str, str, str, str, bool]] = []
    for e in etapas:
        padrao_marcado = False
        for s in e.saidas:
            fid = f"Flow_{_ncname(e.id)}_{_ncname(s.destino)}"
            padrao = False
            if e.tipo == "decisao" and not padrao_marcado:
                if not s.condicao.strip() or re.fullmatch(r"(?i)\s*(sim|yes|s)\s*", s.condicao):
                    padrao = padrao_marcado = True
            fluxos.append((fid, e.id, s.destino, s.condicao.strip(), padrao))
    if len({f[0] for f in fluxos}) != len(fluxos):
        raise ValueError("há duas saídas idênticas entre o mesmo par de etapas.")
    padrao_de = {f[1]: f[0] for f in fluxos if f[4]}
    entrada_de: dict[str, list[str]] = {e.id: [] for e in etapas}
    saida_de: dict[str, list[str]] = {e.id: [] for e in etapas}
    for fid, o, d, _, _ in fluxos:
        saida_de[o].append(fid)
        entrada_de[d].append(fid)

    pontos: dict[str, list[tuple[int, int]]] = {}
    for fid, o, d, _, _ in fluxos:
        ox, oy, ow, oh = caixa[o]
        dx, dy, dw, dh = caixa[d]
        if (o, d) in retornos or nivel[d] <= nivel[o]:
            base = max(oy + oh, dy + dh) + 30
            pontos[fid] = [(ox + ow // 2, oy + oh), (ox + ow // 2, base), (dx + dw // 2, base), (dx + dw // 2, dy + dh)]
        else:
            sx, sy, tx, ty = ox + ow, oy + oh // 2, dx, dy + dh // 2
            if sy == ty:
                pontos[fid] = [(sx, sy), (tx, ty)]
            else:
                mx = (sx + tx) // 2
                pontos[fid] = [(sx, sy), (mx, sy), (mx, ty), (tx, ty)]
    return Layout(etapas, nivel, retornos, raias, topo_raia, altura_raia, largura_total, altura_total,
                  caixa, fluxos, pontos, xml_id, padrao_de, entrada_de, saida_de)


def construir_bpmn(titulo: str, etapas: list[EtapaBpmn]) -> str:
    lay = calcular_layout(etapas)
    xml_id, raias, caixa = lay.xml_id, lay.raias, lay.caixa
    L: list[str] = []
    L.append('<?xml version="1.0" encoding="UTF-8"?>')
    L.append(
        '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
        'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" '
        'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" '
        'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" '
        'id="Definitions_1" targetNamespace="http://bpmn.io/schema/bpmn">'
    )
    L.append('  <bpmn:collaboration id="Collaboration_1">')
    L.append(f'    <bpmn:participant id="Participant_1" name={quoteattr(titulo)} processRef="Process_1" />')
    L.append("  </bpmn:collaboration>")
    L.append('  <bpmn:process id="Process_1" isExecutable="false">')
    L.append('    <bpmn:laneSet id="LaneSet_1">')
    for i, r in enumerate(raias, 1):
        L.append(f'      <bpmn:lane id="Lane_{i}" name={quoteattr(r)}>')
        for e in etapas:
            if e.raia == r:
                L.append(f"        <bpmn:flowNodeRef>{xml_id[e.id]}</bpmn:flowNodeRef>")
        L.append("      </bpmn:lane>")
    L.append("    </bpmn:laneSet>")
    for e in etapas:
        tag = {"inicio": "startEvent", "fim": "endEvent", "tarefa": "task", "decisao": "exclusiveGateway"}[e.tipo]
        extra = f' default="{lay.padrao_de[e.id]}"' if e.id in lay.padrao_de else ""
        L.append(f'    <bpmn:{tag} id="{xml_id[e.id]}" name={quoteattr(e.nome)}{extra}>')
        for fid in lay.entrada_de[e.id]:
            L.append(f"      <bpmn:incoming>{fid}</bpmn:incoming>")
        for fid in lay.saida_de[e.id]:
            L.append(f"      <bpmn:outgoing>{fid}</bpmn:outgoing>")
        L.append(f"    </bpmn:{tag}>")
    for fid, o, d, cond, _ in lay.fluxos:
        nome = f" name={quoteattr(cond)}" if cond else ""
        L.append(f'    <bpmn:sequenceFlow id="{fid}" sourceRef="{xml_id[o]}" targetRef="{xml_id[d]}"{nome} />')
    L.append("  </bpmn:process>")

    L.append('  <bpmndi:BPMNDiagram id="BPMNDiagram_1">')
    L.append('    <bpmndi:BPMNPlane id="BPMNPlane_1" bpmnElement="Collaboration_1">')
    L.append(
        f'      <bpmndi:BPMNShape id="Participant_1_di" bpmnElement="Participant_1" isHorizontal="true">'
        f'<dc:Bounds x="{MARGEM}" y="{MARGEM}" width="{lay.largura_total - MARGEM}" height="{lay.altura_total}" /></bpmndi:BPMNShape>'
    )
    for i, r in enumerate(raias, 1):
        L.append(
            f'      <bpmndi:BPMNShape id="Lane_{i}_di" bpmnElement="Lane_{i}" isHorizontal="true">'
            f'<dc:Bounds x="{MARGEM + LARGURA_CABECALHO_RAIA}" y="{lay.topo_raia[r]}" '
            f'width="{lay.largura_total - MARGEM - LARGURA_CABECALHO_RAIA}" height="{lay.altura_raia[r]}" /></bpmndi:BPMNShape>'
        )
    for e in etapas:
        x, yy, w, h = caixa[e.id]
        marcador = ' isMarkerVisible="true"' if e.tipo == "decisao" else ""
        L.append(
            f'      <bpmndi:BPMNShape id="{xml_id[e.id]}_di" bpmnElement="{xml_id[e.id]}"{marcador}>'
            f'<dc:Bounds x="{x}" y="{yy}" width="{w}" height="{h}" /></bpmndi:BPMNShape>'
        )
    for fid, *_ in lay.fluxos:
        waypoints = "".join(f'<di:waypoint x="{px}" y="{py}" />' for px, py in lay.pontos[fid])
        L.append(f'      <bpmndi:BPMNEdge id="{fid}_di" bpmnElement="{fid}">{waypoints}</bpmndi:BPMNEdge>')
    L.append("    </bpmndi:BPMNPlane>")
    L.append("  </bpmndi:BPMNDiagram>")
    L.append("</bpmn:definitions>")
    return "\n".join(L)
