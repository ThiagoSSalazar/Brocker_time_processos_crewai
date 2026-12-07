# Arquitetura do pipeline

## Objetivo

Produzir, para um processo, apenas:

- diagnóstico **AS-IS** (`01_as_is.json`);
- modelagem **AS-IS** e sua revisão (`02_modelagem_as_is.json`, `03_revisao_as_is.json`);
- proposta **TO-BE** (`04_to_be.json`);
- modelagem **TO-BE** (`05_modelagem_to_be.json`);
- auditoria e parecer final (`06_auditoria_consistencia.json`, `07_parecer_final.json`);
- BPMNs AS-IS/TO-BE (`bpmn_as_is.bpmn`, `bpmn_to_be.bpmn`).

Não existem artefatos de RACI, procedimento, especificação Bitrix, personalização,
DOCX ou PDF.

## Ordem de execução

```
Engenheiro ──> Analista ──> Especialista ──> Auditor
  00            01, 02, 03      04, 05          06, 07
```

O `tasks.yaml` é a fonte da ordem, do contexto e do `output_file`. O `crew.py`
adiciona somente o que o YAML não expressa: ferramentas, modelos Pydantic e
guardrails.

## Validações

- `pacote.erros_to_be`: rastreabilidade problema → melhoria, IDs únicos e KPIs.
- `pacote.erros_modelagem_as_is` / `erros_revisao_as_is`: fluxo BPMN válido e
  cobertura mínima de tarefas.
- `pacote.erros_modelagem`: fluxo TO-BE válido e cobertura mínima de tarefas.
- `bpmn_builder.validar`: um início, ao menos um fim, IDs únicos, saídas
  existentes, sem autorreferência, todas as etapas alcançáveis, cardinalidade de
  saídas por tipo.
- `main._gerar`: repete as validações antes de publicar e bloqueia a publicação
  se a auditoria ou o parecer não aprovarem.

## Correções do Auditor

O parecer pode rejeitar o pacote e agrupar correções por agente. O orquestrador
mapeia o artefato citado para o agente que o produziu e reexecuta a partir da
primeira tarefa desse agente. O Engenheiro e o Auditor não recebem correções de
artefatos: o primeiro só produz o plano; o segundo não corrige o que audita.

## Publicação no LUCI

O LUCI é opcional (`--sem-luci`). Quando ativo, o pipeline consulta a pasta
autorizada, publica os BPMNs AS-IS/TO-BE depois da aprovação e registra os IDs
remotos para conferência e liberação. Não há criação de pipelines, tarefas ou
Caderno.
