# Governança de dados

## Objetivo

Garantir que o repositório público contenha apenas código, configuração e
documentação, sem expor dados de clientes, credenciais ou artefatos gerados.

## Classificação

| Classe | Exemplos | Onde pode ficar |
|---|---|---|
| **Público** | código, `README.md`, `docs/`, `docker/`, `.env.example` | Git |
| **Interno** | configurações sem segredo, nomes de variáveis | Git |
| **Confidencial** | fontes de clientes, textos extraídos, BPMNs, pareceres | somente local |
| **Secreto** | `.env`, tokens, chaves, credenciais | somente local/cofre |

## Fronteira do repositório

Versionado:

- `src/` — código do pipeline;
- `docs/` — arquitetura e esta política;
- `docker/` — imagem do sandbox;
- `README.md`, `SECURITY.md`, `pyproject.toml`, `uv.lock`, `.env.example`;
- `.gitkeep` das pastas de trabalho, apenas para preservar a estrutura.

Não versionado:

- `entrada/` — documentos-fonte dos clientes;
- `processados/` — originais já processados;
- `output/` — artefatos, BPMNs, `governanca.sqlite3`, logs e orçamento;
- `sandbox/` — arquivos temporários dos agentes;
- `.env` — chaves e tokens reais.

## Ciclo de vida local

1. O documento entra em `entrada/<Departamento>/`.
2. O pipeline lê o texto e registra hash e metadados no SQLite local.
3. Os artefatos da versão ficam em `output/_processos/<processo>/vNNNN/`.
4. Após sucesso, o original vai para `processados/<Departamento>/`.
5. A homologação humana é registrada no SQLite local.
6. A retenção e o descarte são responsabilidade do operador local.

O `output/governanca.sqlite3` contém texto de fontes e hashes; por isso é
**confidencial** e nunca deve ser anexado a issues, PRs ou releases.

## Controles técnicos

- `.gitignore` bloqueia segredos, documentos, artefatos e bancos locais.
- `.env.example` documenta variáveis sem valores reais.
- O pipeline calcula SHA-256 das fontes e dos artefatos.
- O manifesto de homologação vincula a decisão humana aos bytes entregues.
- A tabela `eventos` do SQLite é imutável (triggers de `UPDATE`/`DELETE`).
- O LUCI é opcional; sem credenciais, rode com `--sem-luci`.

## Checklist antes de publicar

```bash
# 1. O que será enviado
git status --short
git ls-files --others --exclude-standard

# 2. Nenhum arquivo sensível entrou no índice
git ls-files | grep -Ei '\.(pdf|docx?|xlsx?|csv|bpmn|sqlite3|log|jsonl)$'

# 3. Nenhum segredo óbvio no conteúdo
git grep -n -I -E 'sk-[A-Za-z0-9_-]{20,}|gh[pous]_[A-Za-z0-9]{20,}|luci_[A-Za-z0-9]{20,}' -- .

# 4. O .env continua ignorado
git check-ignore -v .env
```

Se qualquer comando listar um dado confidencial, remova do índice antes do
commit:

```bash
git rm --cached <arquivo>
```

## Incidentes

Em caso de exposição:

1. revogar e rotacionar o segredo;
2. remover do histórico (`git filter-repo` ou BFG);
3. force push e revisar forks, caches e cópias;
4. registrar o incidente;
5. avaliar comunicação de dados pessoais conforme a LGPD.

## LGPD e dados pessoais

Documentos de processos podem conter nomes, e-mails e responsáveis. Trate-os
como dados pessoais: não versionar, não colar em prompts públicos, não anexar a
issues e anonimizar qualquer exemplo antes de publicar.
