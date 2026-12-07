"""Preserva respostas recusadas sem substituir a última saída válida da tarefa."""
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .governanca import digest


def registrar(saida, erros, tarefa, nome, orcamento=None):
    arquivo = tarefa.output_file
    if not arquivo or "{" in arquivo:
        raise ValueError("Registro de rejeição exige output_file interpolado da execução.")
    pasta = Path(arquivo).parent.parent / "rejeicoes" / nome
    pasta.mkdir(parents=True, exist_ok=True)
    obj = saida.pydantic
    fluxo = getattr(obj, "fluxo", None)
    dados = {
        "id": uuid.uuid4().hex,
        "data_utc": datetime.now(timezone.utc).isoformat(),
        "run_id": getattr(orcamento, "run_id", None),
        "tarefa": nome,
        "agente": tarefa.agent.role.strip() if tarefa.agent else None,
        "tentativa_rejeitada": len(list(pasta.glob("*.json"))) + 1,
        "erros": erros,
        "resposta_bruta": saida.raw,
        "resposta_estruturada": obj.model_dump(mode="json") if obj is not None else None,
        "inicios": sum(e.tipo == "inicio" for e in fluxo) if fluxo is not None else None,
        "ids": [e.id for e in fluxo] if fluxo is not None else None,
    }
    destino = pasta / (dados["id"] + ".json")
    # Arquivo exclusivo; nenhuma tentativa anterior ou checkpoint é sobrescrito.
    fd = os.open(destino, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    registro = getattr(orcamento, "registro", None)
    if registro:
        with registro.tx() as db:
            registro.evento(db, dados["run_id"], "tentativa_rejeitada", {
                "tarefa": nome, "arquivo": str(destino), "sha256": digest(destino.read_bytes()),
                "erros": erros,
            })
    return destino
