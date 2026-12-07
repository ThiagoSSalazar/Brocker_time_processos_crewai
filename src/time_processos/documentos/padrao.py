"""Normalização de texto e nomes de pasta usados pelo pipeline."""
import re
import unicodedata


def sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")


def slug(texto: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "-", sem_acento(texto)).strip("-")
    return base or "sem-nome"


def pasta_saida(departamento: str, processo: str) -> str:
    """Padrão: <Departamento>/<Processo>"""
    return f"{slug(departamento)}/{slug(processo)}"
