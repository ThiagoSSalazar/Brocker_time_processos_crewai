# Política de segurança

## Versões suportadas

A branch `main` é a única versão mantida. Não há suporte a versões antigas.

## Como reportar

Não abra issue pública para vulnerabilidades, credenciais expostas ou dados de
clientes. Use **Security → Report a vulnerability** no GitHub (Security
Advisory privado) e descreva:

- o componente afetado;
- o impacto;
- os passos mínimos de reprodução;
- a versão ou commit.

## Escopo

Esta política cobre o código, os prompts, as configurações e as integrações
deste repositório. Documentos de clientes, artefatos gerados e o banco local de
governança **não** fazem parte do repositório público.

## Regras de dados

- **Nunca** versionar `.env`, tokens, chaves ou credenciais.
- **Nunca** versionar documentos de clientes (`entrada/`, `processados/`).
- **Nunca** versionar saídas do pipeline (`output/`, `sandbox/`).
- Exemplos, fixtures e testes devem ser sintéticos ou anonimizados.
- O `.gitignore` bloqueia por padrão PDF, DOCX, XLSX, CSV, BPMN, logs e SQLite.
- O arquivo `.env.example` contém apenas nomes de variáveis, sem valores reais.

## Se houver vazamento

1. Revogue e rotacione imediatamente o token ou a chave exposta.
2. Remova o dado do histórico com `git filter-repo` (ou BFG) e faça force push.
3. Verifique se o conteúdo foi copiado, indexado ou publicado em outro lugar.
4. Registre o incidente e comunique os responsáveis, quando aplicável.
5. Se houver dado pessoal, avalie as obrigações de comunicação previstas na LGPD.

## Boas práticas para contribuições

- Rode a checagem de `docs/governanca-de-dados.md` antes de cada push.
- Não desative o `.gitignore` para forçar o envio de dados de clientes.
- Não inclua dados reais em prompts, logs, issues ou capturas de tela.
- Prefira nomes genéricos (`Empresa A`, `Processo X`) em exemplos públicos.
