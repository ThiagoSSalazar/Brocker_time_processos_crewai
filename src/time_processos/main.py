#!/usr/bin/env python
"""Pontos de entrada da equipe de processos.

Processar tudo o que estiver em entrada/ (um documento por vez, na ordem dos agentes):
    crewai run            (ou: uv run run_crew)

Processar um único arquivo, de qualquer pasta:
    uv run run_crew <arquivo.pdf|docx|txt|md> [--departamento Compras] [--processo "Pedido de compra"]
        [--empresas "..."] [--anexos planilha.csv ...] [--sem-luci]

O resultado são os artefatos AS-IS, TO-BE, os BPMNs e o parecer do Auditor.
Não há geração de DOCX nem de PDF.
"""
import argparse
import json
import shutil
import subprocess
from dataclasses import asdict
import os
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv

from . import lote
from .crew import TimeProcessos
from .execucao import Limites
from .governanca import Registro, Conflito, digest, normalizar
from . import entrega, orquestracao
from .documentos import pacote
from .documentos.bpmn_builder import validar as validar_fluxo, construir_bpmn
from .documentos.models import consolidar_modelagem
from .lote import Documento, Resultado
from .tools import luci_tools
from .tools.sandbox_tools import arquivar_sandbox, garantir_imagem, reset_sandbox

warnings.filterwarnings("ignore", category=SyntaxWarning, module="pysbd")

RAIZ = Path(__file__).resolve().parents[2]
ENTRADA = RAIZ / "entrada"
PROCESSADOS = RAIZ / "processados"
OUTPUT = Path(os.getenv("TIME_PROCESSOS_OUTPUT_DIR", str(RAIZ / "output"))).resolve()

# Chaves ficam só no .env da raiz do projeto (equipe_processos/.env); nunca vão para o Git.
load_dotenv(RAIZ / ".env")

TAREFAS_OBRIGATORIAS = (
    "planejar_processamento", "mapear_as_is", "modelar_as_is", "revisar_as_is",
    "propor_to_be", "modelar_to_be",
)
TAREFAS_AUDITORIA = ("auditar_consistencia_pacote", "emitir_parecer_final")


def _preparar_luci(sem_luci: bool) -> bool:
    """Confirma token e permissão de escrita ANTES de gastar chamadas do modelo."""
    luci_tools.limpar_registro()
    motivo = ""
    ativo = False
    if sem_luci:
        motivo = "desativado por --sem-luci"
    elif not luci_tools.luci_configurado():
        motivo = "não configurado (defina MCP_LUCI_KEY e LUCI_API_KEY no .env)"
    else:
        try:
            print(luci_tools.verificar_acesso())
            ativo = True
        except luci_tools.LuciErro as e:
            raise SystemExit(f"LUCI indisponível: {e}\nCorrija o acesso ou rode com --sem-luci.")
    if not ativo:
        print(f"Aviso: LUCI {motivo}. Os diagramas não serão criados.")
    os.environ["TIME_PROCESSOS_LUCI"] = "1" if ativo else "0"
    return ativo


def _gerar(doc: Documento, luci_ativo: bool, job: dict, material: str) -> Resultado:
    """Roda a equipe inteira na ordem do tasks.yaml sobre um documento."""
    reset_sandbox(doc.anexos)  # sandbox limpo para cada documento
    luci_tools.limpar_registro()  # zera registro e limites de chamadas do LUCI

    pasta = Path(job["pasta"])
    pasta.mkdir(parents=True, exist_ok=True)
    registro = Registro(OUTPUT / "governanca.sqlite3")
    repositorios = entrega.consultar(registro, job, doc.processo) if luci_ativo else {
        "LUCI": "desativado explicitamente; sem consulta ou publicação remota"
    }

    inputs = {
        "processo_id": job["processo"], "run_id": job["id"], "versao": job["versao"],
        "pasta_execucao": str(pasta.resolve()),
        "pasta": pasta.relative_to(OUTPUT).as_posix(),  # usado nos output_file do tasks.yaml
        "departamento": doc.departamento,
        "processo": doc.processo,
        "empresas": doc.empresas,
        "material": material,
        "orientacoes": "[]",
        "repositorios": json.dumps(repositorios, ensure_ascii=False),
        "anexos": ", ".join(f"entrada/{a.name}" for a in doc.anexos) or "nenhum",
        "luci": "ATIVO" if luci_ativo else "DESATIVADO",
    }
    equipe = TimeProcessos()
    if hasattr(equipe, "orcamento"):
        equipe.orcamento.registro = registro
        equipe.orcamento.arquivo = pasta / "orcamento.json"
        equipe.orcamento.run_id = job["id"]

    try:
        saidas = orquestracao.executar(equipe, inputs)
    finally:
        if hasattr(equipe, "orcamento"):
            (pasta / "orcamento.json").write_text(json.dumps(equipe.orcamento.resumo(), indent=2), encoding="utf-8")

    faltando = [n for n in TAREFAS_OBRIGATORIAS + TAREFAS_AUDITORIA if saidas.get(n) is None]
    if faltando:
        raise lote.ErroDocumento(f"saída estruturada ausente para: {faltando}. Nada foi gerado.")

    as_is = saidas["mapear_as_is"]
    revisao = saidas["revisar_as_is"]
    to_be = saidas["propor_to_be"]
    modelagem_to_be = saidas["modelar_to_be"]
    auditoria = saidas["auditar_consistencia_pacote"]
    parecer = saidas["emitir_parecer_final"]

    modelagem = consolidar_modelagem(revisao, modelagem_to_be)
    (pasta / "modelagem_consolidada.json").write_text(modelagem.model_dump_json(indent=2), encoding="utf-8")

    # Os BPMNs são gerados deterministicamente a partir dos fluxos validados.
    erros: list[str] = []
    try:
        validar_fluxo(modelagem.fluxo_as_is)
        (pasta / "bpmn_as_is.bpmn").write_text(
            construir_bpmn(doc.processo + " — AS-IS", modelagem.fluxo_as_is), encoding="utf-8")
    except ValueError as e:
        erros.append(f"Fluxo AS-IS inválido: {e}")
    try:
        validar_fluxo(modelagem.fluxo)
        (pasta / "bpmn_to_be.bpmn").write_text(
            construir_bpmn(doc.processo + " — TO-BE", modelagem.fluxo), encoding="utf-8")
    except ValueError as e:
        erros.append(f"Fluxo TO-BE inválido: {e}")

    # Validação determinística final também impede que uma saída inválida contorne os guardrails.
    erros += pacote.erros_to_be(as_is, to_be)
    erros += pacote.erros_modelagem(modelagem)
    erros += pacote.erros_revisao_as_is(as_is, revisao)

    bloqueado = bool(
        erros
        or auditoria.parecer_consistencia != "aprovado"
        or parecer.decisao != "aprovado_para_homologacao"
    )
    pendencias = list(erros)
    pendencias += [f"Auditoria {f.artefato} {f.local}: {f.correcao_minima}"
                   for f in auditoria.falhas if f.gravidade == "bloqueante"]
    pendencias += [f"Auditoria semântica {f.artefato} {f.local}: {f.correcao_minima}"
                   for f in parecer.falhas_semanticas if f.gravidade == "grave"]
    pendencias += [f"GAP: {g.descricao} — {g.pergunta}" for g in as_is.gaps]

    # Só publica no LUCI depois de o Auditor aprovar e as regras objetivas passarem.
    if luci_ativo and not bloqueado:
        entrega.publicar_modelagens(registro, job, doc, modelagem)
        if luci_tools.REGISTRO:
            try:
                luci_tools.exportar_artefatos(pasta / "luci")
            except luci_tools.LuciErro as e:
                print(f"Aviso: não foi possível exportar os arquivos do LUCI: {e}")

    arquivar_sandbox(pasta / "evidencias_sandbox")
    (pasta / "estado_revisao.json").write_text(json.dumps({
        "bloqueado": bloqueado,
        "run_id": job["id"],
        "processo_id": job["processo"],
        "versao": job["versao"],
        "pendencias": pendencias,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Artefatos: {pasta}  |  parecer: {parecer.decisao}")
    for a in luci_tools.REGISTRO:
        print(f"LUCI ({a.tipo}): {a.url}")
    return Resultado(
        doc,
        ok=not bloqueado,
        erro="Revisão bloqueada; confira as pendências." if bloqueado else "",
        pasta=pasta,
        parecer=parecer.decisao,
    )


def _processar(doc: Documento, luci_ativo: bool) -> Resultado:
    registro = Registro(OUTPUT / "governanca.sqlite3")
    fontes = []
    for origem in dict.fromkeys(doc.fontes or [doc.arquivo]):
        fontes.append({"hash": digest(origem.read_bytes()), "nome": origem.name, "texto": lote.ler_material(origem)})
    # Binary annexes are retained by hash and reused when complementary sources arrive.
    anexos = []
    for origem in doc.anexos:
        h = digest(origem.read_bytes())
        destino = OUTPUT / "_fontes" / digest(doc.empresas.casefold()) / (h + origem.suffix.lower())
        destino.parent.mkdir(parents=True, exist_ok=True)
        if not destino.exists():
            shutil.copy2(origem, destino)
        fontes.append({"hash": h, "nome": origem.name, "texto": str(destino.resolve()), "tipo": "anexo"})
    job, todas, repetido = registro.reservar(doc.empresas, doc.departamento, doc.processo, fontes,
                                           OUTPUT / "_processos", doc.processo_id)
    pasta = Path(job["pasta"])
    if repetido:
        return Resultado(
            doc,
            ok=job["estado"] in {"rascunho", "homologado"},
            pasta=pasta,
            parecer="Reutilizado: " + job["estado"],
            erro="Versão já bloqueada; corrija as fontes." if job["estado"] == "bloqueado" else "",
        )
    pasta.mkdir(parents=True, exist_ok=True)
    for f in todas:
        if f["tipo"] == "anexo":
            anexos.append(Path(f["texto"]))
    material = "\n\n".join("FONTE: " + f["nome"] + " [SHA256=" + f["hash"] + "]\n" + f["texto"]
                              for f in todas if f["tipo"] == "texto")
    pedido = pasta / "pedido.json"
    try:
        if len(material) > lote._limite_caracteres():
            raise lote.ErroDocumento("Fontes consolidadas excedem TIME_PROCESSOS_MAX_CHARS; revise o escopo.")
        dados = asdict(doc)
        dados.update(arquivo=str(doc.arquivo), anexos=[str(a) for a in anexos], fontes=[str(f) for f in doc.fontes])
        pedido.write_text(json.dumps({"doc": dados, "job": job, "material": material, "luci": luci_ativo}, ensure_ascii=False), encoding="utf-8")
        timeout = Limites.ambiente().segundos
        with (pasta / "execucao.log").open("w", encoding="utf-8") as log:
            r = subprocess.run([sys.executable, "-m", "time_processos.worker", str(pedido)], cwd=RAIZ,
                               stdout=log, stderr=subprocess.STDOUT, timeout=timeout,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if r.returncode:
            raise lote.ErroDocumento(f"Execução interrompida. Consulte {pasta / 'execucao.log'}")
        resultado = json.loads((pasta / "resultado_worker.json").read_text(encoding="utf-8"))
        estado = "rascunho" if resultado["ok"] else "bloqueado"
        registro.finalizar(job["id"], estado)
        print(f"Execução: {job['id']} | Processo: {job['processo']} | Versão: {job['versao']}")
        return Resultado(doc, ok=resultado["ok"], pasta=pasta,
                         parecer=resultado["parecer"], erro=resultado["erro"])
    except BaseException as e:
        registro.finalizar(job["id"], "interrompido" if isinstance(e, (subprocess.TimeoutExpired, KeyboardInterrupt)) else "falhou", type(e).__name__)
        raise


def _resumo(resultados: list[Resultado]) -> None:
    ok = [r for r in resultados if r.ok]
    falhas = [r for r in resultados if not r.ok]
    print("\n" + "=" * 70)
    print(f"RESUMO: {len(ok)} processado(s), {len(falhas)} com falha, de {len(resultados)}.")
    for r in ok:
        destino = f" -> {r.arquivado_em.relative_to(RAIZ)}" if r.arquivado_em else " (original fora de entrada/, não movido)"
        print(f"  [ok]    {r.documento.arquivo.name}  |  {r.pasta}  |  {r.parecer}{destino}")
    for r in falhas:
        print(f"  [falha] {r.documento.arquivo.name}: {r.erro}  (continua em entrada/)")
    if ok:
        print("\nArtefatos AS-IS/TO-BE e BPMNs em output/. Homologue e libere no LUCI quando aplicável.")


def run():
    ap = argparse.ArgumentParser(description="Equipe de Processos da Brocker. Sem argumentos, processa tudo o que estiver em entrada/.")
    ap.add_argument("arquivo", nargs="?", help="Um único arquivo (PDF, DOCX, TXT ou MD) de qualquer pasta. Omita para processar entrada/")
    ap.add_argument("--departamento", help="Padrão: subpasta de entrada/, palavra do nome do arquivo ou 'Geral'")
    ap.add_argument("--processo", help="Padrão: nome do arquivo")
    ap.add_argument("--empresas", default="Não informado")
    ap.add_argument("--anexos", nargs="*", default=[], help="Arquivos de apoio (csv, xlsx...) copiados para sandbox/entrada/ (só com um arquivo)")
    ap.add_argument("--sem-luci", action="store_true", help="Não consulta nem publica diagramas no LUCI")
    ap.add_argument("--processo-id", help="Vincula uma nova fonte a um processo já registrado da mesma empresa")
    operacao = ap.add_mutually_exclusive_group()
    operacao.add_argument("--status", metavar="RUN_ID", help="Consulta o estado registrado, sem chamar IA")
    operacao.add_argument("--homologar", metavar="RUN_ID", help="Registra decisão humana da versão exata")
    operacao.add_argument("--liberar", metavar="RUN_ID", help="Retoma somente a liberação remota de uma versão homologada")
    ap.add_argument("--versao", type=int)
    ap.add_argument("--responsavel")
    ap.add_argument("--motivo")
    args = ap.parse_args()
    if args.status or args.homologar or args.liberar:
        registro = Registro(OUTPUT / "governanca.sqlite3")
        rid = args.status or args.homologar or args.liberar
        if args.status:
            print(json.dumps(registro.obter(rid), ensure_ascii=False, indent=2))
            return
        if args.homologar:
            if not args.versao or not args.responsavel or not args.motivo:
                ap.error("--homologar exige --versao, --responsavel, --motivo e --empresas")
            if registro.entregas(rid):
                _preparar_luci(False)
                entrega.conferir_entregas(registro, rid)
            registro.homologar(rid, args.versao, args.responsavel, args.motivo, args.empresas)
            print("Homologação registrada. Os arquivos revisados permanecem imutáveis.")
            return
        _preparar_luci(False)
        # Empresa exigida também na retomada da liberação.
        with registro.tx() as db:
            p = db.execute("SELECT p.empresa FROM processos p JOIN execucoes e ON p.id=e.processo WHERE e.id=?", (rid,)).fetchone()
        if not p or p[0] != normalizar(args.empresas):
            raise Conflito("Execução não encontrada nesta empresa.")
        entrega.liberar_homologados(registro, rid)
        print("Liberação remota conferida.")
        return

    if args.arquivo:
        arquivo = Path(args.arquivo).resolve()
        if not arquivo.is_file():
            raise SystemExit(f"Arquivo não encontrado: {arquivo}")
        anexos = [Path(a).resolve() for a in args.anexos]
        for a in anexos:
            if not a.is_file():
                raise SystemExit(f"Anexo não encontrado: {a}")
        documentos = [Documento(
            arquivo,
            args.departamento or lote.inferir_departamento(arquivo, ENTRADA),
            args.processo or lote.inferir_processo(arquivo),
            args.empresas, anexos, processo_id=args.processo_id,
        )]
    else:
        if args.anexos:
            raise SystemExit("--anexos só vale quando você informa um arquivo.")
        ENTRADA.mkdir(exist_ok=True)
        arquivos, ignorados = lote.listar(ENTRADA)
        for ign in ignorados:
            print(f"Ignorado (formato não suportado): {ign.relative_to(ENTRADA)}")
        if not arquivos:  # fila vazia não é erro: termina normalmente (o crewai run não deve mostrar falha)
            print(f"Nenhum documento em {ENTRADA}. Coloque PDF, DOCX, TXT ou MD nessa pasta e rode de novo.")
            return
        documentos = lote.montar_documentos(arquivos, ENTRADA)
        for d in documentos:
            if args.departamento:
                d.departamento = args.departamento
            d.empresas = args.empresas

    if args.processo_id and not args.arquivo:
        ap.error("--processo-id exige um arquivo; fontes complementares usam o mesmo ID")
    if normalizar(args.empresas) in {"", "não informado", "nao informado"}:
        ap.error("Informe --empresas para identificar e isolar o processo antes de iniciar.")
    os.chdir(RAIZ)  # os output_file do tasks.yaml são relativos à raiz do projeto
    print(f"{len(documentos)} documento(s) na fila:")
    for i, d in enumerate(documentos, 1):
        print(f"  {i}. {d.arquivo.name}  ->  {d.departamento} / {d.processo}")

    # Docker e LUCI são conferidos uma vez, antes de gastar o modelo no primeiro documento.
    garantir_imagem()
    luci_ativo = _preparar_luci(args.sem_luci)

    resultados = lote.processar_lote(documentos, ENTRADA, PROCESSADOS, lambda d: _processar(d, luci_ativo))
    _resumo(resultados)
    if any(not r.ok for r in resultados):
        raise SystemExit(1)
