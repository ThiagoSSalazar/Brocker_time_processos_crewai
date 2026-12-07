"""Entrega determinística dos BPMNs; nenhum especialista recebe escrita remota.

Uma criação de resultado desconhecido exige conciliação humana. Nunca repetir
automaticamente um POST de criação após timeout ou resposta perdida.
"""
import os

from .documentos.bpmn_builder import construir_bpmn
from .governanca import Conflito, digest
from .tools import luci_tools as luci


def listar_paginas():
    dados = luci._cliente.chamar("pages.list")
    if isinstance(dados, dict):
        dados = dados.get("pages", dados.get("items"))
    if not isinstance(dados, list):
        raise Conflito("LUCI não forneceu inventário completo; publicação bloqueada.")
    return dados


def consultar(registro, job, processo):
    paginas = listar_paginas()
    pasta = (os.getenv("LUCI_PASTA_ID") or "").strip()
    if not pasta:
        raise Conflito("Defina LUCI_PASTA_ID para delimitar o destino autorizado.")
    with registro.tx() as db:
        conhecidos = {r[0] for r in db.execute("SELECT remoto FROM entregas WHERE remoto IS NOT NULL")}
    candidatos = [p for p in paginas if p.get("type") == "diagram"
                  and (p.get("folderId") == pasta or p.get("parentId") == pasta)
                  and p.get("id") not in conhecidos]
    if candidatos:
        raise Conflito("Existem artefatos não vinculados na pasta autorizada do LUCI. Título diferente não prova processo novo. Concilie antes de gerar outro processo: "
                       + ", ".join(p["id"] for p in candidatos))
    return {"pasta_autorizada": pasta, "paginas_consultadas": len(paginas), "processo_id": job["processo"]}


def conteudo_remoto(item):
    return luci._cliente.chamar("pages.get", id=item["remoto"]).get("content", "")


def _publicar_bpmn(registro, job, doc, tipo, xml):
    base = f"{doc.empresas}_{doc.processo}_v{job['versao']:04d}_{job['processo'][:8]}"
    titulo = ("RASCUNHO_" + tipo + "_" + base)[:200]
    existentes = [e for e in registro.entregas(job["id"]) if e["tipo"] == tipo]
    if existentes:
        item = existentes[0]
        if item["estado"] != "confirmada" or item["hash"] != digest(xml) or digest(conteudo_remoto(item)) != item["hash"]:
            raise Conflito("Entrega já reservada, incerta ou alterada; não recriar o BPMN.")
        luci._registrar("diagrama", item["remoto"], titulo)
        return
    registro.entrega(job["id"], tipo, "reservada")
    r = luci._cliente.chamar("diagrams.create", title=titulo, template="blank", folderId=os.environ["LUCI_PASTA_ID"])
    remoto = r["id"]
    registro.entrega(job["id"], tipo, "criada", remoto)
    luci._cliente.chamar("pages.update", id=remoto, patch={"content": xml})
    if luci._cliente.chamar("pages.get", id=remoto).get("content") != xml:
        raise Conflito("Conteúdo BPMN não confirmado no LUCI; não recriar.")
    registro.entrega(job["id"], tipo, "confirmada", remoto, digest(xml))
    luci._registrar("diagrama", remoto, titulo)


def publicar_as_is(registro, job, doc, fluxo):
    base = f"{doc.empresas}_{doc.processo}_v{job['versao']:04d}_{job['processo'][:8]}"
    _publicar_bpmn(registro, job, doc, "BPMN_AS-IS", construir_bpmn("BPMN_AS-IS_" + base, fluxo))


def publicar_modelagens(registro, job, doc, modelagem):
    """Publica os dois BPMNs finais (AS-IS revisado e TO-BE) no LUCI."""
    base = f"{doc.empresas}_{doc.processo}_v{job['versao']:04d}_{job['processo'][:8]}"
    fluxos = [("BPMN_AS-IS", modelagem.fluxo_as_is), ("BPMN_TO-BE", modelagem.fluxo)]
    for tipo, fluxo in fluxos:
        _publicar_bpmn(registro, job, doc, tipo, construir_bpmn(tipo + "_" + base, fluxo))


def conferir_entregas(registro, run):
    for item in registro.entregas(run):
        if item["estado"] != "confirmada" or digest(conteudo_remoto(item)) != item["hash"]:
            raise Conflito("Artefato remoto mudou ou está incompleto; homologação/entrega bloqueada.")


def liberar_homologados(registro, run):
    if registro.obter(run)["estado"] != "homologado":
        raise Conflito("Somente versões homologadas podem ser liberadas.")
    conferir_entregas(registro, run)
    for item in registro.entregas(run):
        pagina = luci._cliente.chamar("pages.get", id=item["remoto"])
        titulo = pagina.get("title", "")
        if titulo.startswith("RASCUNHO_"):
            novo = "HOMOLOGADO_" + titulo[len("RASCUNHO_"):]
            luci._cliente.chamar("pages.update", id=item["remoto"], patch={"title": novo[:200]})
            if luci._cliente.chamar("pages.get", id=item["remoto"]).get("title") != novo[:200]:
                raise Conflito("Liberação remota não confirmada; execute --liberar novamente.")
        elif not titulo.startswith("HOMOLOGADO_"):
            raise Conflito("Título remoto alterado manualmente; concilie antes de liberar.")
    with registro.tx() as db:
        registro.evento(db, run, "liberacao_confirmada", {}, "Engenheiro de Processos")
