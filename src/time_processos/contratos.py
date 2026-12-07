"""Contrato compartilhado por quem produz, revisa e valida a modelagem."""

CONTRATO_FLUXO = (
    "Contrato de fluxo v1 (formato interno): exatamente um evento 'inicio' e pelo menos um 'fim'; "
    "IDs únicos; nome e raia preenchidos; referências de saída existentes; "
    "nenhuma autorreferência; todas as etapas alcançáveis a partir do início; "
    "'fim' sem saídas; 'inicio' e 'tarefa' com exatamente uma saída; "
    "'decisao' com pelo menos duas saídas. Preserve os fatos das fontes; "
    "se não for possível representá-los neste formato, solicite esclarecimento humano, sem inventar uma sequência."
)
CONTRATO_AS_IS = CONTRATO_FLUXO + (
    " Informação ausente permanece 'Não informado' e gera pergunta para a área responsável. "
    "Não antecipe melhorias TO-BE."
)
