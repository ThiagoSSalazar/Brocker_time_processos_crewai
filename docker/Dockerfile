# Imagem do sandbox dos agentes (usada por tools/sandbox_tools.py).
# Construída automaticamente na primeira execução: docker build -t brocker-sandbox:1 docker/
# Precisa de internet só na construção; a execução dos scripts roda sem rede.
FROM python:3.13-slim

RUN pip install --no-cache-dir pandas openpyxl python-docx pyyaml

RUN useradd --uid 1000 --create-home sandbox
USER sandbox
WORKDIR /workspace
