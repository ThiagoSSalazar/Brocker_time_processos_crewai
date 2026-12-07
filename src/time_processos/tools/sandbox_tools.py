"""Ferramentas de sandbox dos agentes.

Regra de ouro: os agentes NUNCA executam código na máquina. Ler, listar e gravar
arquivos só funcionam dentro da pasta `sandbox/`; executar script só acontece
dentro de um contêiner Docker descartável.

Camadas de defesa da execução:
  1. isolamento: contêiner novo a cada execução (--rm);
  2. acesso mínimo: só `sandbox/` é montada (e `sandbox/entrada/` fica somente leitura);
  3. sem rede (--network none), sem privilégios, sistema de arquivos somente leitura;
  4. limites de memória, CPU, processos e tempo.

Limite honesto: o script pode apagar ou alterar o que estiver em `sandbox/` (exceto
`entrada/`). Por isso `sandbox/` só deve conter cópias, nunca originais.
"""
import shutil
import subprocess
import uuid
from pathlib import Path

from crewai.tools import tool

# src/time_processos/tools/sandbox_tools.py -> raiz do projeto
RAIZ = Path(__file__).resolve().parents[3]
SANDBOX_DIR = RAIZ / "sandbox"
ENTRADA_DIR = SANDBOX_DIR / "entrada"
DOCKERFILE_DIR = RAIZ / "docker"

IMAGEM = "brocker-sandbox:1"
TIMEOUT_EXECUCAO_S = 120
LIMITE_SAIDA = 10_000
LIMITE_LEITURA = 20_000
LIMITE_ESCRITA = 1_000_000
EXTENSOES_ESCRITA = {".py", ".txt", ".md", ".json", ".csv", ".yaml", ".yml"}


# ---------------------------------------------------------------------------
# Administração (funções chamadas pelo main.py, NÃO são ferramentas dos agentes)
# ---------------------------------------------------------------------------
def _docker(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def garantir_imagem() -> None:
    """Confirma que o Docker está ligado e que a imagem do sandbox existe (constrói se faltar)."""
    try:
        info = _docker("info", "--format", "{{.ServerVersion}}")
    except FileNotFoundError:
        raise SystemExit("Docker não encontrado. Instale o Docker Desktop e tente de novo.")
    except subprocess.TimeoutExpired:
        raise SystemExit("O Docker não respondeu. Abra o Docker Desktop e tente de novo.")
    if info.returncode != 0:
        raise SystemExit("O Docker Desktop não está em execução. Abra-o, aguarde iniciar e tente de novo.")
    if _docker("image", "inspect", IMAGEM).returncode == 0:
        return
    print(f"Construindo a imagem {IMAGEM} (só na primeira vez; precisa de internet)...")
    build = subprocess.run(["docker", "build", "-t", IMAGEM, str(DOCKERFILE_DIR)], text=True)
    if build.returncode != 0:
        raise SystemExit(f"Falha ao construir a imagem {IMAGEM}.")


def reset_sandbox(anexos: list[Path] | None = None) -> None:
    """Limpa o sandbox e copia os anexos (cópias!) para `sandbox/entrada/`."""
    if SANDBOX_DIR.exists():
        for item in SANDBOX_DIR.iterdir():
            if item.name == ".gitkeep":
                continue
            shutil.rmtree(item) if item.is_dir() else item.unlink()
    SANDBOX_DIR.mkdir(exist_ok=True)
    ENTRADA_DIR.mkdir(exist_ok=True)
    for anexo in anexos or []:
        shutil.copy2(anexo, ENTRADA_DIR / anexo.name)


def arquivar_sandbox(destino: Path) -> None:
    """Guarda uma cópia do que os agentes produziram, para rastreabilidade."""
    if destino.exists():
        shutil.rmtree(destino)
    shutil.copytree(SANDBOX_DIR, destino, ignore=shutil.ignore_patterns(".gitkeep"))


# ---------------------------------------------------------------------------
# Segurança de caminhos
# ---------------------------------------------------------------------------
def _resolver(nome: str, *, para_escrita: bool = False) -> Path:
    """Converte um nome relativo em caminho dentro do sandbox, bloqueando escapes."""
    if not nome or not nome.strip():
        raise ValueError("informe o nome do arquivo.")
    caminho = (SANDBOX_DIR / nome.strip().replace("\\", "/")).resolve()
    if not caminho.is_relative_to(SANDBOX_DIR.resolve()):
        raise ValueError("caminho fora da pasta sandbox não é permitido.")
    if para_escrita:
        if caminho.is_relative_to(ENTRADA_DIR.resolve()):
            raise ValueError("a pasta entrada/ é somente leitura.")
        if caminho.suffix.lower() not in EXTENSOES_ESCRITA:
            raise ValueError(f"extensão não permitida. Use uma de: {sorted(EXTENSOES_ESCRITA)}.")
    return caminho


def _cortar(texto: str, limite: int) -> str:
    return texto if len(texto) <= limite else texto[:limite] + f"\n... [cortado: {len(texto) - limite} caracteres]"


# ---------------------------------------------------------------------------
# Ferramentas
# ---------------------------------------------------------------------------
@tool("List Sandbox Files")
def list_sandbox_files() -> str:
    """Lista os arquivos da pasta sandbox (inclui subpastas, como entrada/), com o tamanho em bytes."""
    SANDBOX_DIR.mkdir(exist_ok=True)
    arquivos = sorted(p for p in SANDBOX_DIR.rglob("*") if p.is_file() and p.name != ".gitkeep")
    if not arquivos:
        return "A pasta sandbox está vazia."
    linhas = [f"{p.relative_to(SANDBOX_DIR).as_posix()}  ({p.stat().st_size} bytes)" for p in arquivos[:200]]
    return "\n".join(linhas)


@tool("Read Sandbox File")
def read_sandbox_file(filename: str) -> str:
    """Lê um arquivo de texto da pasta sandbox. filename é o caminho relativo, por exemplo 'entrada/dados.csv'."""
    try:
        caminho = _resolver(filename)
        if not caminho.is_file():
            return f"ERRO: arquivo não encontrado: {filename}"
        return _cortar(caminho.read_text(encoding="utf-8", errors="replace"), LIMITE_LEITURA)
    except ValueError as e:
        return f"ERRO: {e}"


@tool("Write Sandbox File")
def write_sandbox_file(filename: str, content: str) -> str:
    """Grava um arquivo de texto na pasta sandbox, substituindo se já existir. Não grava em entrada/."""
    try:
        if len(content) > LIMITE_ESCRITA:
            return "ERRO: conteúdo grande demais."
        caminho = _resolver(filename, para_escrita=True)
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_text(content, encoding="utf-8")
        return f"Arquivo gravado: {filename} ({len(content)} caracteres)."
    except ValueError as e:
        return f"ERRO: {e}"


@tool("Run Sandbox Python File")
def run_sandbox_python(filename: str) -> str:
    """Executa um arquivo .py da pasta sandbox dentro de um contêiner Docker isolado, sem internet.
    Há pandas, openpyxl, python-docx e pyyaml disponíveis. Devolve a saída (stdout), os erros (stderr) e o código de saída."""
    try:
        caminho = _resolver(filename)
    except ValueError as e:
        return f"ERRO: {e}"
    if caminho.suffix.lower() != ".py" or not caminho.is_file():
        return f"ERRO: informe um arquivo .py existente na sandbox: {filename}"

    ENTRADA_DIR.mkdir(parents=True, exist_ok=True)
    nome = f"sandbox-{uuid.uuid4().hex[:8]}"
    comando = [
        "docker", "run", "--rm", "--name", nome,
        "--network", "none",
        "--memory", "512m", "--cpus", "1", "--pids-limit", "128",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--read-only", "--tmpfs", "/tmp",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "--mount", f"type=bind,src={SANDBOX_DIR.resolve()},dst=/workspace",
        "--mount", f"type=bind,src={ENTRADA_DIR.resolve()},dst=/workspace/entrada,readonly",
        "-w", "/workspace",
        IMAGEM, "python", caminho.relative_to(SANDBOX_DIR.resolve()).as_posix(),
    ]
    try:
        r = subprocess.run(comando, capture_output=True, text=True, timeout=TIMEOUT_EXECUCAO_S)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", nome], capture_output=True)
        return f"ERRO: tempo limite de {TIMEOUT_EXECUCAO_S}s excedido. O contêiner foi encerrado."
    except FileNotFoundError:
        return "ERRO: Docker não encontrado."
    partes = [f"código de saída: {r.returncode}"]
    if r.stdout:
        partes.append("stdout:\n" + _cortar(r.stdout, LIMITE_SAIDA))
    if r.stderr:
        partes.append("stderr:\n" + _cortar(r.stderr, LIMITE_SAIDA))
    return "\n".join(partes)


# Conjuntos entregues no crew.py. Nem todo agente recebe tudo:
#   leitura   -> quem só consulta (curador, revisor)
#   completo  -> quem precisa gerar e rodar scripts (analista, especialista)
ferramentas_leitura = [list_sandbox_files, read_sandbox_file]
ferramentas_completas = [list_sandbox_files, read_sandbox_file, write_sandbox_file, run_sandbox_python]


def _nunca_cachear(*_args, **_kwargs) -> bool:
    """O cache do CrewAI devolveria sempre o mesmo resultado a ferramentas sem argumentos
    (list_sandbox_files) ou ao reexecutar o mesmo script depois de alterá-lo."""
    return False


for _t in ferramentas_completas:  # contém também as de leitura
    _t.cache_function = _nunca_cachear
