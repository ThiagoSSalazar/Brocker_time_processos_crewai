"""Fila de documentos: entrada/ -> processamento um a um -> processados/.

Regras:
  - cada arquivo de `entrada/` (inclusive em subpastas) é processado separadamente, em ordem alfabética;
  - o departamento vem da subpasta (entrada/Compras/pedido.pdf), ou de uma palavra do nome do arquivo
    (compras_pedido.pdf), ou cai em "Geral". O nome do processo vem do nome do arquivo;
  - se o documento foi processado, o ORIGINAL vai para `processados/` (mesma subpasta);
  - se falhou, o arquivo continua em `entrada/` e o lote segue com o próximo;
  - só arquivos que estão dentro de `entrada/` são movidos: nada fora dela é tocado.
"""
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .documentos.padrao import sem_acento

EXTENSOES = {".pdf", ".docx", ".txt", ".md"}
PREFIXOS_IGNORADOS = (".", "~$")  # .gitkeep, arquivos ocultos e temporários do Word
MIN_CARACTERES = 200  # abaixo disso o documento provavelmente é uma imagem escaneada ou está vazio

APELIDOS_DEPARTAMENTO = {
    "financeiro": "Financeiro",
    "compras": "Compras",
    "rh": "RH",
    "marketing": "Marketing",
    "ti": "TI",
    "estoque": "Estoque e CD",
    "transporte": "Transporte",
}


class ErroDocumento(Exception):
    """Problema com um documento específico (formato, senha, sem texto...). O lote segue para o próximo."""


@dataclass
class Documento:
    arquivo: Path
    departamento: str
    processo: str
    empresas: str = "Não informado"
    anexos: list[Path] = field(default_factory=list)
    fontes: list[Path] = field(default_factory=list)
    processo_id: str | None = None


@dataclass
class Resultado:
    documento: Documento
    ok: bool
    pasta: Path | None = None
    parecer: str = ""
    erro: str = ""
    arquivado_em: Path | None = None


# ---------------------------------------------------------------------------
# Descoberta
# ---------------------------------------------------------------------------
def listar(entrada: Path) -> tuple[list[Path], list[Path]]:
    """(arquivos a processar, arquivos ignorados por formato), ambos em ordem alfabética."""
    validos, ignorados = [], []
    for caminho in sorted(entrada.rglob("*"), key=lambda p: str(p).casefold()):
        if not caminho.is_file() or caminho.name.startswith(PREFIXOS_IGNORADOS):
            continue
        (validos if caminho.suffix.lower() in EXTENSOES else ignorados).append(caminho)
    return validos, ignorados


def _reconhecer(texto: str) -> str | None:
    for token in re.split(r"[^a-z0-9]+", sem_acento(texto).lower()):
        if token in APELIDOS_DEPARTAMENTO:
            return APELIDOS_DEPARTAMENTO[token]
    return None


def inferir_departamento(arquivo: Path, raiz: Path) -> str:
    try:
        partes = arquivo.resolve().relative_to(raiz.resolve()).parts
    except ValueError:
        partes = ()
    if len(partes) > 1:  # entrada/<Departamento>/arquivo
        return _reconhecer(partes[0]) or partes[0].strip()
    return _reconhecer(arquivo.stem) or "Geral"


def inferir_processo(arquivo: Path) -> str:
    nome = re.sub(r"[_\-.]+", " ", arquivo.stem)
    nome = re.sub(r"\s+", " ", nome).strip()
    return (nome[0].upper() + nome[1:]) if nome else "Documento"


def montar_documentos(arquivos: list[Path], raiz: Path) -> list[Documento]:
    """Agrupa fontes complementares do mesmo departamento/processo, sem criar sufixos artificiais."""
    from .documentos.padrao import pasta_saida

    usados: dict[str, Documento] = {}
    documentos = []
    for arq in arquivos:
        departamento, processo = inferir_departamento(arq, raiz), inferir_processo(arq)
        chave = pasta_saida(departamento, processo)
        if chave in usados:
            usados[chave].fontes.append(arq.resolve())
        else:
            doc = Documento(arq.resolve(), departamento, processo, fontes=[arq.resolve()])
            usados[chave] = doc
            documentos.append(doc)
    return documentos


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------
def _limite_caracteres() -> int:
    try:
        return int(os.getenv("TIME_PROCESSOS_MAX_CHARS", "150000"))
    except ValueError:
        return 150_000


def _ler_pdf(caminho: Path) -> str:
    import pdfplumber
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    try:
        with pdfplumber.open(str(caminho)) as pdf:
            paginas = [(pagina.extract_text() or "").strip() for pagina in pdf.pages]
    except PDFPasswordIncorrect as e:
        raise ErroDocumento("o PDF está protegido por senha.") from e
    except Exception as e:
        raise ErroDocumento(f"não consegui abrir o PDF ({type(e).__name__}).") from e
    texto = "\n\n".join(f"[Página {i}]\n{t}" for i, t in enumerate(paginas, 1) if t)
    if len(texto.strip()) < MIN_CARACTERES:
        raise ErroDocumento(
            "o PDF não tem texto selecionável (provavelmente é uma imagem escaneada). "
            "A leitura de imagens (OCR) ainda não está disponível: converta o PDF em texto ou envie a versão em Word."
        )
    return texto


def _ler_docx(caminho: Path) -> str:
    from docx import Document as Docx

    try:
        doc = Docx(str(caminho))
    except Exception as e:
        raise ErroDocumento(f"não consegui abrir o Word ({type(e).__name__}).") from e
    partes = [p.text for p in doc.paragraphs if p.text.strip()]
    for tabela in doc.tables:
        for linha in tabela.rows:
            partes.append(" | ".join(c.text.strip() for c in linha.cells))
    return "\n".join(partes)


def ler_material(caminho: Path) -> str:
    sufixo = caminho.suffix.lower()
    if sufixo == ".pdf":
        texto = _ler_pdf(caminho)
    elif sufixo == ".docx":
        texto = _ler_docx(caminho)
    elif sufixo in {".txt", ".md"}:
        bruto = caminho.read_bytes()
        try:
            texto = bruto.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = bruto.decode("latin-1")
    else:
        raise ErroDocumento(f"formato não suportado: {sufixo}. Use PDF, DOCX, TXT ou MD.")
    if len(texto.strip()) < 50:
        raise ErroDocumento("o documento está vazio ou quase vazio.")
    limite = _limite_caracteres()
    if len(texto) > limite:
        raise ErroDocumento(
            f"o documento tem {len(texto):,} caracteres e o limite é {limite:,} "
            "(ele vai inteiro para o modelo). Divida o documento ou aumente TIME_PROCESSOS_MAX_CHARS."
        )
    return texto


# ---------------------------------------------------------------------------
# Arquivamento e lote
# ---------------------------------------------------------------------------
def arquivar(arquivo: Path, raiz_entrada: Path, destino: Path) -> Path | None:
    """Move o original para `processados/`, mantendo a subpasta. Fora de `entrada/` não mexe."""
    arquivo, raiz_entrada = arquivo.resolve(), raiz_entrada.resolve()
    if not arquivo.is_relative_to(raiz_entrada):
        return None
    relativo = arquivo.relative_to(raiz_entrada)
    alvo = destino / relativo
    if alvo.exists():
        alvo = alvo.with_name(f"{alvo.stem}_{datetime.now():%Y%m%d-%H%M%S}{alvo.suffix}")
    alvo.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(arquivo), str(alvo))
    pasta = arquivo.parent  # remove subpastas que ficaram vazias (a própria entrada/ nunca é removida)
    while pasta != raiz_entrada and pasta.is_dir() and not any(pasta.iterdir()):
        pasta.rmdir()
        pasta = pasta.parent
    return alvo


def processar_lote(
    documentos: list[Documento],
    raiz_entrada: Path,
    processados: Path,
    processador: Callable[[Documento], Resultado],
    log: Callable[[str], None] = print,
) -> list[Resultado]:
    """Processa um documento por vez. Uma falha não interrompe o lote."""
    resultados: list[Resultado] = []
    total = len(documentos)
    for i, doc in enumerate(documentos, 1):
        log(f"\n=== [{i}/{total}] {doc.arquivo.name}  ->  {doc.departamento} / {doc.processo} ===")
        try:
            res = processador(doc)
        except (ErroDocumento, Exception) as e:  # noqa: BLE001 - o lote continua; o erro vai para o resumo
            res = Resultado(doc, ok=False, erro=f"{type(e).__name__}: {e}" if not isinstance(e, ErroDocumento) else str(e))
        if res.ok:
            res.arquivado_em = arquivar(doc.arquivo, raiz_entrada, processados)
            for fonte in doc.fontes:
                if fonte.resolve() != doc.arquivo.resolve():
                    arquivar(fonte, raiz_entrada, processados)
        resultados.append(res)
    return resultados
