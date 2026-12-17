# Parecer complementar 2 — Comparação campo a campo dos CSVs

*Emitido em 2026-12-17, após Gepetito anexar o CSV verificado (Python 3.13.5, SQLite 3.46.1; 24.731 bytes; MD5 `e7b32c0304f51b9e89a872c98afd6c6c`; SHA-256 `332579cc75d696085943bc4d96023f512d5775bf4f2fd327763c6fd8f1975666`). Versão para publicação: caminhos locais e referências a materiais não publicados foram editados e marcados com `[…]`; o texto integral foi preservado localmente. Texto conforme emitido, salvo essas edições. A comparação pode ser repetida com `../supplementary/comparar_csv.py`.*

**A divergência é real, mas trivial: 28 células da coluna `score_fts5`, todas com diferença de 1 ULP (um bit na mantissa do double). Nenhuma ordenação nem conclusão do experimento é afetada.**

## A fidelidade do arquivo anexo

Salvei o CSV anexo em arquivo próprio `[…]`, longe dos originais. Com terminadores CRLF (o que o módulo `csv` grava), ele dá exatamente 24.731 bytes e MD5 `e7b32c0304f51b9e89a872c98afd6c6c`, o hash declarado por Gepetito. Logo, o anexo é fielmente o arquivo verificado por Gepetito, e a comparação abaixo é legítima.

## Resultado da comparação (160 linhas × 18 colunas = 2.880 células)

| Verificação | Resultado |
|---|---|
| Colunas e número de linhas | Iguais |
| Células divergentes | **28**, todas em `score_fts5` |
| Distância das divergências | 1 ULP em todas (erro relativo máximo 1,28e-16) |
| Registros (config, consulta, id) afetados | 16 |
| `score` (cálculo em Python), `rank`, `tf`, `df`, IDF, comprimentos | **Idênticos** |
| Ordenação nativa, com grupos de empate | **Idêntica** nos dois ambientes |
| Empates nativos | 14 grupos nos dois |
| Pares em que a ordem nativa contradiz o score do script (A, C) | 0 nos dois |

**Os 20 bytes de diferença** vêm de 20 linhas em que o meu SQLite grava um dígito a mais na cauda do float: `-0.8730871350729931` contra `-0.873087135072993`, e `-1.7461742701459861` contra `-1.746174270145986`. As demais divergências (por exemplo `…382` contra `…383`) mantêm o mesmo comprimento. Isso fecha a contagem: 12 linhas de 0,873… mais 8 de 1,746… dão exatamente 20.

## Causa

- Python 3.13.5 e 3.12.13 produzem a coluna `score` de forma idêntica. Portanto, a aritmética em Python, o `math.log` e a serialização via `csv` não contribuem.
- A divergência fica **confinada ao valor devolvido pelo `bm25()` do SQLite** (3.46.1 contra 3.53.1).
- **Não consigo atribuí-la a uma causa específica.** Candidatas: alteração do código do `bm25()` entre as versões, diferença de compilação, ou instrução fused multiply-add (FMA) se as plataformas diferem. A minha é arm64 (macOS), e a de Gepetito não sei. Para isolar, seria preciso rodar a mesma versão do SQLite nas duas arquiteturas ou duas versões na mesma máquina. Não fiz nenhum dos dois testes e não vou afirmar qual é a causa.
- O critério do script (`math.isclose` com rel_tol=1e-10) é muito mais frouxo que essa discrepância. Em ambos os ambientes o erro relativo máximo entre o script e o nativo é 2,15e-16, o que deixa claro que o `assert` valida a correspondência matemática, não a igualdade de bits.

## Efeito sobre ordenações e conclusões

- A ordenação do CSV vem da coluna `score` (Python), que é idêntica nos dois arquivos, então o `rank` coincide nos 160 registros.
- A ordenação pelo valor nativo também coincide, inclusive nos empates. Os pares empatados no FTS5 (por exemplo os registros 1 e 4 em C para `memoria`) continuam exatamente empatados nos dois ambientes, cada um com o mesmo valor em ambos os pares.
- As conclusões científicas (conjunto recuperado, efeito do piso do IDF em A, empates) não mudam.

## Recomendações antes do commit

1. **Não tratar o hash do CSV como invariante científico.** Ele depende da versão do SQLite. Um teste de reprodução automatizado deve comparar o CSV com tolerância numérica (1–2 ULP) na coluna `score_fts5`, e os demais campos por igualdade exata.
2. **Documentar no repositório** os hashes dos dois ambientes com sua procedência (3.46.1 e 3.53.1, Python 3.13.5 e 3.12.13), e declarar que a única diferença é 1 ULP em `score_fts5`.
3. **Escolher um CSV canônico** para o commit. Qualquer um serve cientificamente.
4. As recomendações do parecer 1 permanecem. Entre elas, marcar empates no CSV e acrescentar a varredura de N.

---

*Nota editorial (2026-12-17, ao preparar este arquivo):* o parecer 4 esclarece que, no parecer 1, a varredura de N e a marcação de empates estavam classificadas como correções indispensáveis; a frase "entre elas" no item 4 não dizia a categoria. Ambos os CSVs foram preservados (`../results/`); nenhum foi escolhido como canônico.
