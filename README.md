# Brocker — Time de Processos com CrewAI

Pipeline CrewAI que transforma fontes de um processo em **AS-IS**, **TO-BE** e
**BPMNs** (AS-IS e TO-BE). O resultado nasce como **rascunho**; a revisão técnica
não substitui a homologação humana.

Não há geração de RACI, procedimento, especificação Bitrix, DOCX ou PDF.

## Equipe

Workflow estritamente sequencial: **Engenheiro → Analista → Especialista → Auditor**.

| # | Tarefa | Agente | Arquivo em `output/{pasta}/etapas/` |
|---|---|---|---|
| 00 | `planejar_processamento` | Engenheiro de Processos | `00_plano_engenheiro.json` |
| 01 | `mapear_as_is` | Analista de Processos | `01_as_is.json` |
| 02 | `modelar_as_is` | Analista de Processos | `02_modelagem_as_is.json` |
| 03 | `revisar_as_is` | Analista de Processos | `03_revisao_as_is.json` |
| 04 | `propor_to_be` | Especialista em Melhoria de Processos | `04_to_be.json` |
| 05 | `modelar_to_be` | Especialista em Melhoria de Processos | `05_modelagem_to_be.json` |
| 06 | `auditar_consistencia_pacote` | Auditor Técnico | `06_auditoria_consistencia.json` |
| 07 | `emitir_parecer_final` | Auditor Técnico | `07_parecer_final.json` |

O Engenheiro apenas delimita escopo e delega. O Analista produz e revisa o AS-IS.
O Especialista propõe as melhorias e modela o TO-BE. O Auditor não participa da
construção: ele audita o pacote e emite o parecer final.

## Artefatos

Além dos JSONs de etapa, cada execução grava na pasta da versão:

- `modelagem_consolidada.json` — fluxo AS-IS revisado + fluxo TO-BE;
- `bpmn_as_is.bpmn` e `bpmn_to_be.bpmn` — BPMN 2.0 com layout, gerados de forma
  determinística a partir dos fluxos validados;
- `estado_revisao.json` — bloqueio, pendências e metadados da revisão;
- `orcamento.json` — consumo de chamadas/tokens da execução;
- `luci/` — cópia dos `.bpmn` publicados no LUCI, quando ativo.

O parecer final é `aprovado_para_homologacao` ou `rejeitado`. Em caso de rejeição,
as correções são agrupadas pelo agente que produziu o artefato
(`analista_processos` ou `especialista_melhoria`); o Engenheiro e o Auditor não
recebem correções de artefatos.

## Como rodar

```bash
# processa tudo o que estiver em entrada/
uv run run_crew --empresas "Empresa"

# um arquivo específico
uv run run_crew caminho/processo.pdf --departamento Compras \
  --processo "Pedido de compra" --empresas "Empresa"

# sem consultar/publicar no LUCI
uv run run_crew --empresas "Empresa" --sem-luci
```

Formatos de entrada: PDF, DOCX, TXT e MD. A leitura de PDF/DOCX é usada apenas
para extrair o texto das fontes; o pipeline não gera esses formatos.

## LUCI

Com `MCP_LUCI_KEY` e `LUCI_API_KEY` configurados, o pipeline:

1. consulta a pasta autorizada (`LUCI_PASTA_ID`) antes de iniciar;
2. publica os BPMNs AS-IS e TO-BE somente depois de o Auditor aprovar e as regras
   objetivas passarem;
3. exporta os `.bpmn` publicados para `luci/`;
4. permite homologar e liberar a versão por linha de comando.

## Governança

- `output/governanca.sqlite3` registra processos, fontes, execuções e decisões.
- Fontes idênticas reutilizam a versão sem chamar o modelo novamente.
- A homologação é humana e exige `--versao`, `--responsavel` e `--motivo`.
- `--status RUN_ID` mostra o estado registrado.

## Governança de dados

O repositório público versiona **apenas código, configuração e documentação**.
Fontes de clientes, artefatos gerados e o registro local de governança ficam
fora do Git:

| Caminho | Conteúdo | Versionado? |
|---|---|---|
| `src/`, `docs/`, `docker/` | código e documentação | sim |
| `.env.example` | nomes de variáveis, sem valores | sim |
| `.env` | chaves e tokens reais | **não** |
| `entrada/` | documentos-fonte dos clientes | **não** |
| `processados/` | originais já processados | **não** |
| `output/` | artefatos, BPMNs, SQLite e logs | **não** |
| `sandbox/` | arquivos temporários dos agentes | **não** |

Regras:

- Nunca commitar `.env`, documentos de clientes ou saídas do pipeline.
- Exemplos e testes devem ser sintéticos ou anonimizados.
- O `.gitignore` bloqueia PDF, DOCX, XLSX, CSV, BPMN, logs e SQLite por padrão.
- Antes de publicar, siga a checagem de `docs/governanca-de-dados.md`.
- Vulnerabilidades e vazamentos devem seguir `SECURITY.md`.

## Validação

A suíte automatizada foi removida na simplificação atual. A qualidade é
sustentada por guardrails de schema, validações determinísticas de fluxo e
rastreabilidade, auditoria independente e homologação humana.
