"""Registro transacional local de processos, fontes, execuções e decisões humanas.

SQLite serializa a reserva da versão; uma execução ativa bloqueia outra do mesmo
processo. O hash identifica conteúdo, nunca a identidade do processo.
"""
import hashlib
import json
import os
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class Conflito(ValueError):
    pass


def agora():
    return datetime.now(timezone.utc).isoformat()


def normalizar(valor):
    return " ".join(unicodedata.normalize("NFKC", valor).casefold().split())


def digest(valor):
    return hashlib.sha256(valor if isinstance(valor, bytes) else valor.encode()).hexdigest()


def manifesto(pasta):
    """Vincula a homologação aos bytes de todos os entregáveis da versão."""
    return digest(json.dumps([
        (p.relative_to(pasta).as_posix(), digest(p.read_bytes()))
        for p in sorted(pasta.rglob("*")) if p.is_file()
        and p.name not in {"pedido.json", "resultado_worker.json"}
    ], ensure_ascii=False))


class Registro:
    def __init__(self, arquivo):
        self.arquivo = Path(arquivo)
        self.arquivo.parent.mkdir(parents=True, exist_ok=True)
        with self.tx() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS processos (
                    id TEXT PRIMARY KEY, empresa TEXT NOT NULL, chave TEXT NOT NULL,
                    versao INTEGER NOT NULL DEFAULT 0, UNIQUE(empresa,chave));
                CREATE TABLE IF NOT EXISTS fontes (
                    processo TEXT NOT NULL, hash TEXT NOT NULL, nome TEXT NOT NULL,
                    texto TEXT NOT NULL, tipo TEXT NOT NULL DEFAULT 'texto', PRIMARY KEY(processo,hash));
                CREATE TABLE IF NOT EXISTS execucoes (
                    id TEXT PRIMARY KEY, processo TEXT NOT NULL, versao INTEGER NOT NULL,
                    assinatura TEXT NOT NULL, estado TEXT NOT NULL, pasta TEXT NOT NULL,
                    manifesto TEXT, erro TEXT, criado TEXT NOT NULL,
                    UNIQUE(processo,versao));
                CREATE UNIQUE INDEX IF NOT EXISTS uma_execucao_ativa ON execucoes(processo)
                    WHERE estado='executando';
                CREATE TABLE IF NOT EXISTS eventos (
                    id INTEGER PRIMARY KEY, execucao TEXT, tipo TEXT NOT NULL,
                    ator TEXT NOT NULL, data TEXT NOT NULL, dados TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS eventos_sem_update BEFORE UPDATE ON eventos
                    BEGIN SELECT RAISE(ABORT,'auditoria imutavel'); END;
                CREATE TRIGGER IF NOT EXISTS eventos_sem_delete BEFORE DELETE ON eventos
                    BEGIN SELECT RAISE(ABORT,'auditoria imutavel'); END;
                CREATE TABLE IF NOT EXISTS entregas (
                    execucao TEXT NOT NULL, tipo TEXT NOT NULL, estado TEXT NOT NULL,
                    remoto TEXT, hash TEXT, PRIMARY KEY(execucao,tipo));
                CREATE TABLE IF NOT EXISTS chamadas_llm (
                    id INTEGER PRIMARY KEY, instante REAL NOT NULL);
            """)
            if "tipo" not in {r[1] for r in db.execute("PRAGMA table_info(fontes)")}:
                db.execute("ALTER TABLE fontes ADD COLUMN tipo TEXT NOT NULL DEFAULT 'texto'")

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.arquivo, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def evento(db, run, tipo, dados, ator="pipeline"):
        db.execute("INSERT INTO eventos(execucao,tipo,ator,data,dados) VALUES(?,?,?,?,?)",
                   (run, tipo, ator, agora(), json.dumps(dados, ensure_ascii=False)))

    def reservar(self, empresa, departamento, processo, fontes, raiz, processo_id=None):
        empresa = normalizar(empresa)
        if empresa in {"", "não informado", "nao informado"}:
            raise Conflito("Informe --empresas para isolar e identificar o processo.")
        chave = normalizar(departamento) + "/" + normalizar(processo)
        with self.tx() as db:
            p = db.execute("SELECT * FROM processos WHERE id=?", (processo_id,)).fetchone() if processo_id else db.execute(
                "SELECT * FROM processos WHERE empresa=? AND chave=?", (empresa, chave)).fetchone()
            if processo_id and (not p or p["empresa"] != empresa):
                raise Conflito("ID de processo inexistente ou pertencente a outra empresa.")
            if not p:
                pid = uuid.uuid4().hex
                db.execute("INSERT INTO processos(id,empresa,chave) VALUES(?,?,?)", (pid, empresa, chave))
                p = {"id": pid, "versao": 0}
            pid = p["id"]
            if db.execute("SELECT 1 FROM entregas d JOIN execucoes e ON e.id=d.execucao WHERE e.processo=? AND d.estado!='confirmada'", (pid,)).fetchone():
                raise Conflito("Existe entrega remota incompleta ou de resultado desconhecido. Concilie os IDs antes de tentar outra criação.")
            if db.execute("SELECT 1 FROM execucoes WHERE processo=? AND estado='executando'", (pid,)).fetchone():
                raise Conflito("Já existe execução ativa deste processo. Confira o status antes de retomar.")
            for f in fontes:
                db.execute("INSERT OR IGNORE INTO fontes(processo,hash,nome,texto,tipo) VALUES(?,?,?,?,?)", (pid, f["hash"], f["nome"], f["texto"], f.get("tipo", "texto")))
            todas = [dict(f) for f in db.execute("SELECT * FROM fontes WHERE processo=? ORDER BY hash", (pid,))]
            assinatura = digest(json.dumps([f["hash"] for f in todas]))
            anterior = db.execute("SELECT * FROM execucoes WHERE processo=? AND assinatura=? AND estado IN ('rascunho','homologado','bloqueado') ORDER BY versao DESC LIMIT 1", (pid, assinatura)).fetchone()
            if anterior:
                return dict(anterior), todas, True
            maximo = int(os.getenv("TIME_PROCESSOS_MAX_CONCURRENT_RUNS", "2"))
            por_empresa = int(os.getenv("TIME_PROCESSOS_MAX_COMPANY_RUNS", "1"))
            if maximo < 1 or por_empresa < 1:
                raise Conflito("Limites de concorrência devem ser positivos.")
            ativos = db.execute("SELECT COUNT(*) FROM execucoes WHERE estado='executando'").fetchone()[0]
            ativos_empresa = db.execute("SELECT COUNT(*) FROM execucoes e JOIN processos p ON p.id=e.processo WHERE e.estado='executando' AND p.empresa=?", (empresa,)).fetchone()[0]
            if ativos >= maximo or ativos_empresa >= por_empresa:
                raise Conflito("Cota de execuções concorrentes atingida; entrada preservada para nova tentativa.")
            versao = p["versao"] + 1
            rid = uuid.uuid4().hex
            pasta = str(Path(raiz).resolve() / pid / f"v{versao:04d}")
            db.execute("INSERT INTO execucoes(id,processo,versao,assinatura,estado,pasta,criado) VALUES(?,?,?,?,?,?,?)",
                       (rid, pid, versao, assinatura, "executando", pasta, agora()))
            db.execute("UPDATE processos SET versao=? WHERE id=? AND versao=?", (versao, pid, p["versao"]))
            self.evento(db, rid, "execucao_reservada", {"processo": pid, "versao": versao, "fontes": [f["hash"] for f in todas]})
            return dict(db.execute("SELECT * FROM execucoes WHERE id=?", (rid,)).fetchone()), todas, False

    def obter(self, run):
        with self.tx() as db:
            r = db.execute("SELECT * FROM execucoes WHERE id=?", (run,)).fetchone()
            if not r:
                raise Conflito("Execução não encontrada.")
            return dict(r)

    def finalizar(self, run, estado, erro=""):
        if estado not in {"rascunho", "bloqueado", "falhou", "interrompido"}:
            raise Conflito("Estado final inválido.")
        with self.tx() as db:
            r = db.execute("SELECT * FROM execucoes WHERE id=? AND estado='executando'", (run,)).fetchone()
            if not r:
                raise Conflito("Execução já finalizada ou inexistente.")
            soma = manifesto(Path(r["pasta"])) if estado in {"rascunho", "bloqueado"} else None
            db.execute("UPDATE execucoes SET estado=?,erro=?,manifesto=? WHERE id=?", (estado, erro, soma, run))
            self.evento(db, run, estado, {"erro": erro, "manifesto": soma})

    def homologar(self, run, versao, responsavel, motivo, empresa):
        if not responsavel.strip() or not motivo.strip():
            raise Conflito("Homologação exige responsável e justificativa.")
        with self.tx() as db:
            r = db.execute("SELECT e.*,p.empresa,p.versao AS atual FROM execucoes e JOIN processos p ON p.id=e.processo WHERE e.id=?", (run,)).fetchone()
            if not r or r["empresa"] != normalizar(empresa):
                raise Conflito("Execução não encontrada nesta empresa.")
            if r["estado"] != "rascunho" or r["versao"] != versao or r["atual"] != versao:
                raise Conflito("Somente o rascunho da versão atual pode ser homologado.")
            if r["manifesto"] != manifesto(Path(r["pasta"])):
                raise Conflito("Os artefatos foram alterados após a revisão. Gere uma nova versão.")
            db.execute("UPDATE execucoes SET estado='homologado' WHERE id=? AND estado='rascunho'", (run,))
            self.evento(db, run, "homologado", {"versao": versao, "motivo": motivo, "manifesto": r["manifesto"]}, responsavel.strip())

    def entrega(self, run, tipo, estado, remoto=None, hash_conteudo=None):
        with self.tx() as db:
            if estado == "reservada":
                db.execute("INSERT INTO entregas VALUES(?,?,?,NULL,NULL)", (run, tipo, estado))
            else:
                db.execute("UPDATE entregas SET estado=?,remoto=COALESCE(?,remoto),hash=COALESCE(?,hash) WHERE execucao=? AND tipo=?",
                           (estado, remoto, hash_conteudo, run, tipo))
            self.evento(db, run, "entrega_" + estado, {"tipo": tipo, "remoto": remoto, "hash": hash_conteudo}, "Engenheiro de Processos")

    def entregas(self, run):
        with self.tx() as db:
            return [dict(r) for r in db.execute("SELECT * FROM entregas WHERE execucao=?", (run,))]

    def aguardar_modelo(self, prazo):
        import time
        rpm = int(os.getenv("TIME_PROCESSOS_MAX_RPM", "30"))
        if rpm < 1:
            raise Conflito("TIME_PROCESSOS_MAX_RPM deve ser positivo.")
        while time.monotonic() < prazo:
            with self.tx() as db:
                instante = time.time()
                db.execute("DELETE FROM chamadas_llm WHERE instante<?", (instante - 60,))
                if db.execute("SELECT COUNT(*) FROM chamadas_llm").fetchone()[0] < rpm:
                    db.execute("INSERT INTO chamadas_llm(instante) VALUES(?)", (instante,))
                    return
            time.sleep(min(1, max(0, prazo - time.monotonic())))
        raise Conflito("Prazo esgotado aguardando a cota compartilhada do modelo.")

