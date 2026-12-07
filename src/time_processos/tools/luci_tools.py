"""Ferramentas para construir fluxogramas (BPMN) no LUCI via MCP.

Como funciona
  - O LUCI expõe um servidor MCP (Streamable HTTP, JSON-RPC) em `.../api/mcp`.
    Aqui o cliente fala esse protocolo direto, com `Authorization: Bearer <token>`.
  - Tudo acontece no modo **work** do LUCI.
  - O modelo descreve o FLUXO (etapas, raias, saídas); o XML BPMN com layout é gerado em
    `documentos/bpmn_builder.py`. O modelo nunca escreve XML.
  - O modelo só recebe ferramentas de uma lista fechada (`PERMITIDAS`): criar e ajustar
    diagramas. Não existe exclusão, nem acesso a tarefas, Caderno ou Kanban.
  - Cada artefato criado é registrado em `REGISTRO`; o `main.py` usa esse registro (e não o
    texto do modelo) para exportar os arquivos e citar os links.

Limite de uso (por execução do processo), configurável no .env:
  - `LUCI_MAX_POR_MINUTO` (padrão 30): acima disso a chamada espera, não falha;
  - `LUCI_MAX_CHAMADAS` (padrão 150): teto total; ao atingir, as ferramentas passam a recusar
    e o modelo deve entregar o que já tem (evita laço de tentativas);
  - resposta 429 do LUCI: espera o `Retry-After` (até 30 s) e tenta uma vez de novo.

Configuração (.env): `MCP_LUCI_KEY` = URL do MCP e `LUCI_API_KEY` = token `luci_...`
(também aceitos: `MCP_LUCI_URL` e `API_KEY_LUCI`). O token precisa ser de leitura e escrita.
"""
import json
import os
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx
from crewai.tools import tool

from ..documentos.bpmn_builder import EtapaBpmn, construir_bpmn
from ..documentos.padrao import slug

WORKSPACE = "work"
TIMEOUT_S = 40
# Pasta fixa em Diagramas (id de folders.create) onde todo diagrama gerado é salvo.
PASTA_PADRAO_ID = (os.getenv("LUCI_PASTA_ID") or "").strip()


def _etapas(etapas: list) -> list[EtapaBpmn]:
    """O CrewAI valida os argumentos da ferramenta pelo args_schema, mas devolve dict puro
    (model_dump()), não as instâncias de EtapaBpmn — por isso reconstruímos aqui."""
    return [EtapaBpmn.model_validate(e) if isinstance(e, dict) else e for e in etapas]

# Operações do catálogo do LUCI que o modelo pode usar (lista fechada, sem exclusões).
LEITURA = {
    "workspaces.list", "projects.list", "projects.get", "projects.diagrams.list", "pages.list",
    "folders.targets", "pages.get",
}
ESCRITA = {
    "projects.create", "folders.create", "diagrams.create", "pages.update",
}
PERMITIDAS = LEITURA | ESCRITA


class LuciErro(Exception):
    """Falha ao falar com o LUCI (mensagem já pronta para o modelo ou para o usuário)."""


class _Limitador:
    """Limite de chamadas ao LUCI por execução: teto por minuto (espera) e teto total (recusa)."""

    def __init__(self) -> None:
        self.reiniciar()

    def reiniciar(self) -> None:
        self.total = 0
        self.janela: deque[float] = deque()

    @staticmethod
    def _inteiro(nome: str, padrao: int) -> int:
        try:
            return max(1, int(os.getenv(nome, padrao)))
        except ValueError:
            return padrao

    def autorizar(self) -> None:
        maximo_total = self._inteiro("LUCI_MAX_CHAMADAS", 150)
        por_minuto = self._inteiro("LUCI_MAX_POR_MINUTO", 30)
        if self.total >= maximo_total:
            raise LuciErro(
                f"Limite de {maximo_total} chamadas ao LUCI nesta execução atingido. "
                "Pare de chamar o LUCI e entregue o que já foi criado."
            )
        agora = time.monotonic()
        while self.janela and agora - self.janela[0] >= 60:
            self.janela.popleft()
        if len(self.janela) >= por_minuto:
            time.sleep(max(0.0, 60 - (agora - self.janela[0])) + 0.1)
            self.janela.popleft()
        self.janela.append(time.monotonic())
        self.total += 1


LIMITADOR = _Limitador()


@dataclass
class ArtefatoLuci:
    tipo: str  # "diagrama"
    id: str
    titulo: str
    url: str


REGISTRO: list[ArtefatoLuci] = []


def limpar_registro() -> None:
    """Zera o registro de artefatos e o contador de chamadas (início de cada execução)."""
    REGISTRO.clear()
    LIMITADOR.reiniciar()


# ---------------------------------------------------------------------------
# Cliente MCP
# ---------------------------------------------------------------------------
class _Cliente:
    def __init__(self) -> None:
        self._ferramentas: dict[str, dict] | None = None
        self._sessao: str | None = None
        self._iniciado = False
        self._id = 0

    # --- configuração
    @staticmethod
    def configuracao() -> tuple[str, str]:
        url = (os.getenv("MCP_LUCI_URL") or os.getenv("MCP_LUCI_KEY") or "").strip()
        token = (os.getenv("LUCI_API_KEY") or os.getenv("API_KEY_LUCI") or "").strip()
        if not url.startswith("https://"):
            raise LuciErro("URL do MCP do LUCI ausente. Defina MCP_LUCI_KEY no .env (ex.: https://.../api/mcp).")
        if not token:
            raise LuciErro("Token do LUCI ausente. Defina LUCI_API_KEY no .env (token 'luci_...' de leitura e escrita).")
        return url, token

    @staticmethod
    def base_web() -> str:
        url, _ = _Cliente.configuracao()
        p = urlparse(url)
        return f"{p.scheme}://{p.netloc}"

    # --- transporte
    def _rpc(self, metodo: str, params: dict | None = None, *, notificacao: bool = False) -> dict | None:
        url, token = self.configuracao()
        corpo: dict = {"jsonrpc": "2.0", "method": metodo}
        if params is not None:
            corpo["params"] = params
        if not notificacao:
            self._id += 1
            corpo["id"] = self._id
        cab = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._sessao:
            cab["Mcp-Session-Id"] = self._sessao
        LIMITADOR.autorizar()
        try:
            r = httpx.post(url, json=corpo, headers=cab, timeout=TIMEOUT_S)
            if r.status_code == 429:
                try:
                    espera = min(30.0, float(r.headers.get("retry-after", "5")))
                except ValueError:
                    espera = 5.0
                time.sleep(espera)
                LIMITADOR.autorizar()  # a retentativa também consome a cota
                r = httpx.post(url, json=corpo, headers=cab, timeout=TIMEOUT_S)
        except httpx.HTTPError as e:
            raise LuciErro(f"Não consegui falar com o LUCI: {type(e).__name__}.") from e
        if r.status_code == 429:
            raise LuciErro("O LUCI limitou as requisições (429). Aguarde alguns minutos e tente de novo.")
        if r.status_code == 401:
            raise LuciErro("O LUCI recusou o token (401): inválido, expirado ou revogado. Gere outro em MCP no menu do LUCI.")
        if r.status_code == 403:
            raise LuciErro("O token não tem permissão para esta operação (403). Use um token de leitura e escrita.")
        if r.status_code >= 400:
            raise LuciErro(f"O LUCI respondeu HTTP {r.status_code}.")
        if "mcp-session-id" in r.headers:
            self._sessao = r.headers["mcp-session-id"]
        if notificacao or not r.content:
            return None
        return self._decodificar(r)

    @staticmethod
    def _decodificar(r: httpx.Response) -> dict:
        tipo = r.headers.get("content-type", "")
        if "text/event-stream" in tipo:
            ultimo = None
            for linha in r.text.splitlines():
                if linha.startswith("data:"):
                    ultimo = linha[5:].strip()
            if ultimo is None:
                raise LuciErro("Resposta vazia do LUCI.")
            dados = json.loads(ultimo)
        else:
            dados = r.json()
        if "error" in dados:
            raise LuciErro(f"Erro do LUCI: {dados['error'].get('message', dados['error'])}")
        return dados.get("result", {})

    def _iniciar(self) -> None:
        if self._iniciado:
            return
        self._rpc("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "time-processos", "version": "0.1.0"},
        })
        self._rpc("notifications/initialized", notificacao=True)
        self._iniciado = True

    def ferramentas(self) -> dict[str, dict]:
        if self._ferramentas is None:
            self._iniciar()
            resp = self._rpc("tools/list", {}) or {}
            self._ferramentas = {t["name"]: t for t in resp.get("tools", [])}
        return self._ferramentas

    # --- chamada de operação
    def chamar(self, operacao: str, **payload):
        if operacao not in PERMITIDAS:
            raise LuciErro(f"Operação não permitida: {operacao}.")
        nome = "luci_" + operacao.replace(".", "_")
        disponiveis = self.ferramentas()
        if nome not in disponiveis:
            motivo = "o token é somente leitura" if operacao in ESCRITA else "ela não existe nesta versão do LUCI"
            raise LuciErro(f"A ferramenta {nome} não está disponível ({motivo}).")
        esquema = disponiveis[nome].get("inputSchema", {}).get("properties", {})
        if "workspace" in esquema:  # só quando o token alcança os dois modos
            payload["workspace"] = WORKSPACE
        resp = self._rpc("tools/call", {"name": nome, "arguments": payload}) or {}
        texto = "".join(c.get("text", "") for c in resp.get("content", []) if c.get("type") == "text")
        if resp.get("isError"):
            raise LuciErro(f"{operacao}: {texto or 'falha sem detalhe'}")
        if isinstance(resp.get("structuredContent"), dict) and "result" in resp["structuredContent"]:
            return resp["structuredContent"]["result"]
        try:
            return json.loads(texto)
        except json.JSONDecodeError:
            return texto


_cliente = _Cliente()


def _url_do_item(item_id: str) -> str:
    return f"{_Cliente.base_web()}/diagrams/{item_id}"


def _registrar(tipo: str, item_id: str, titulo: str) -> ArtefatoLuci:
    for a in REGISTRO:
        if a.id == item_id:
            a.titulo = titulo
            return a
    art = ArtefatoLuci(tipo, item_id, titulo, _url_do_item(item_id))
    REGISTRO.append(art)
    return art


def _opcional(**kw) -> dict:
    return {k: v for k, v in kw.items() if v}


def _resumo(obj, limite: int = 6000) -> str:
    texto = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1)
    return texto if len(texto) <= limite else texto[:limite] + "\n... [cortado]"


def _tipo_da_pagina(item_id: str) -> str:
    pagina = _cliente.chamar("pages.get", id=item_id)
    return pagina.get("type", "") if isinstance(pagina, dict) else ""


# ---------------------------------------------------------------------------
# Ferramentas do modelo
# ---------------------------------------------------------------------------
@tool("LUCI - Listar estrutura")
def luci_listar_estrutura() -> str:
    """Lista, no modo Work do LUCI, os workspaces, os projetos (com id) e as pastas de Diagramas (com id).
    Use antes de criar algo, para reutilizar um projeto ou pasta existente em vez de duplicar."""
    try:
        return _resumo({
            "workspaces": _cliente.chamar("workspaces.list"),
            "projetos": _cliente.chamar("projects.list"),
            "pastas_de_diagramas": _cliente.chamar("folders.targets", area="diagrams"),
        })
    except LuciErro as e:
        return f"ERRO: {e}"


@tool("LUCI - Criar projeto")
def luci_criar_projeto(titulo: str, descricao: str = "", workspace_id: str = "") -> str:
    """Cria um projeto no modo Work do LUCI (ex.: 'Brocker - Compras'). workspace_id é opcional.
    Só crie se luci_listar_estrutura não mostrar um projeto equivalente."""
    try:
        proj = _cliente.chamar("projects.create", title=titulo, **_opcional(description=descricao, spaceId=workspace_id))
        return _resumo(proj)
    except LuciErro as e:
        return f"ERRO: {e}"


@tool("LUCI - Criar diagrama BPMN")
def luci_criar_diagrama_bpmn(titulo: str, etapas: list[EtapaBpmn], projeto_id: str = "", pasta_id: str = "") -> str:
    """Cria no LUCI um diagrama BPMN com raias a partir das etapas do fluxo. Informe somente o fluxo:
    o layout e o XML são gerados automaticamente. Regras: exatamente um 'inicio' e ao menos um 'fim';
    'tarefa' e 'inicio' têm uma saída; 'decisao' tem 2 ou mais saídas, e o caminho principal fica sem
    condição (ou 'Sim'); 'raia' usa o papel/área responsável. Em caso de ERRO, corrija o fluxo e
    chame de novo. Devolve o id e o link do diagrama. Para alterar um diagrama já criado use
    'LUCI - Atualizar diagrama BPMN', nunca crie outro."""
    try:
        xml = construir_bpmn(titulo, _etapas(etapas))
    except ValueError as e:
        return f"ERRO no fluxo: {e}"
    pasta_id = pasta_id or PASTA_PADRAO_ID
    try:
        pagina = _cliente.chamar("diagrams.create", title=titulo, template="blank", **_opcional(projectId=projeto_id, folderId=pasta_id))
        item_id = pagina["id"]
        _cliente.chamar("pages.update", id=item_id, patch={"content": xml, "title": titulo})
        lido = _cliente.chamar("pages.get", id=item_id)
        if not isinstance(lido, dict) or "<bpmn:definitions" not in (lido.get("content") or ""):
            return f"ERRO: o diagrama {item_id} foi criado, mas o conteúdo não foi gravado. Tente atualizá-lo."
        art = _registrar("diagrama", item_id, titulo)
        return f"Diagrama criado. id={item_id}  link={art.url}  etapas={len(etapas)}"
    except LuciErro as e:
        return f"ERRO: {e}"


@tool("LUCI - Atualizar diagrama BPMN")
def luci_atualizar_diagrama_bpmn(diagrama_id: str, titulo: str, etapas: list[EtapaBpmn]) -> str:
    """Substitui o fluxo de um diagrama BPMN que já existe no LUCI pelas etapas informadas (envie o fluxo
    COMPLETO, já com a alteração). Mesmas regras de 'LUCI - Criar diagrama BPMN'."""
    try:
        xml = construir_bpmn(titulo, _etapas(etapas))
    except ValueError as e:
        return f"ERRO no fluxo: {e}"
    try:
        if _tipo_da_pagina(diagrama_id) != "diagram":
            return "ERRO: o id informado não é um diagrama BPMN."
        _cliente.chamar("pages.update", id=diagrama_id, patch={"content": xml, "title": titulo})
        art = _registrar("diagrama", diagrama_id, titulo)
        return f"Diagrama atualizado. id={diagrama_id}  link={art.url}  etapas={len(etapas)}"
    except LuciErro as e:
        return f"ERRO: {e}"


ferramentas_luci_construcao = [
    luci_listar_estrutura, luci_criar_projeto, luci_criar_diagrama_bpmn, luci_atualizar_diagrama_bpmn,
]
ferramentas_luci_leitura = [luci_listar_estrutura]


def _nunca_cachear(*_a, **_k) -> bool:
    return False


for _t in ferramentas_luci_construcao:  # inclui as de leitura
    _t.cache_function = _nunca_cachear


# ---------------------------------------------------------------------------
# Funções do main.py (não são ferramentas do modelo)
# ---------------------------------------------------------------------------
def luci_configurado() -> bool:
    try:
        _Cliente.configuracao()
        return True
    except LuciErro:
        return False


def verificar_acesso() -> str:
    """Confirma token, endereço e permissão de escrita antes de gastar chamadas do modelo."""
    _Cliente.configuracao()
    nomes = _cliente.ferramentas()
    faltam = sorted("luci_" + op.replace(".", "_") for op in ESCRITA if "luci_" + op.replace(".", "_") not in nomes)
    if faltam:
        raise LuciErro(f"O token não permite escrever no LUCI (faltam: {', '.join(faltam)}). Gere um token de leitura e escrita.")
    return f"LUCI conectado ({len(nomes)} ferramentas disponíveis)."


def exportar_artefatos(destino: Path) -> list[Path]:
    """Baixa para `destino` o arquivo .bpmn de cada diagrama criado."""
    destino.mkdir(parents=True, exist_ok=True)
    gerados: list[Path] = []
    for art in REGISTRO:
        if art.tipo != "diagrama":
            continue
        base = slug(art.titulo)
        conteudo = _cliente.chamar("pages.get", id=art.id).get("content", "")
        caminho = destino / f"{base}.bpmn"
        caminho.write_text(conteudo, encoding="utf-8")
        gerados.append(caminho)
    return gerados
