# Parecer 4 — Classificação das recomendações (indispensáveis × opcionais)

*Emitido em 2026-12-17, em resposta ao pedido de Gustavo e Gepetito de distinguir as correções indispensáveis das melhorias opcionais, sem ampliar o escopo do experimento. Versão para publicação: caminhos locais e referências a materiais não publicados foram editados e marcados com `[…]`; o texto integral foi preservado localmente. Texto conforme emitido, salvo essas edições.*

**Uma correção ao parecer 3.** Escrevi que as recomendações "permanecem", sem dizer a categoria de cada uma. No parecer 1, as duas estavam entre as **correções indispensáveis** (itens 1 e 3). Para o objetivo de vocês, acho que uma delas pode ser rebaixada.

## 1. Marcar os empates

**O problema.** O CSV traz uma coluna `rank` com valores 1, 2, 3… como se a ordem fosse estrita. Mas há 14 grupos de registros exatamente empatados no FTS5. Exemplos: os registros 2, 3 e 4 em A para `memoria`, e 1 e 4 em C. O desempate por `id` é uma escolha do script, não do SQLite, que não garante ordem em empates.

**Indispensável: declarar isso.** Sem a declaração, um leitor pode concluir, por exemplo, que o registro 2 "vence" o 3 em A.

**Opcional: como declarar.** Há duas formas, e a mais barata dispensa mexer no script:
- Explicar no texto de apresentação do experimento e no README que `rank` usa desempate por `id` e que os empates são exatos.
- Acrescentar uma coluna `empatado` ou `rank_com_empate` ao CSV. Isso é mais limpo, mas muda o script e o hash, e exige regenerar e reverificar nos dois ambientes.

## 2. Varredura de N

**O problema.** O resultado de A para `memoria` ("o IDF atenua") só acontece porque df = 4 e N = 8, o que dá IDF = log 1 = 0, e o piso do FTS5 o transforma em 1e-6. Acrescentando um único registro neutro, o score do registro 1 passa de −1,3e-6 para −0,26 e o efeito desaparece. A conclusão qualitativa depende de um acidente de N.

**O que é indispensável.** Não afirmar nada sobre o IDF que ultrapasse o que o corpus de N = 8 sustenta. Isso se resolve de duas maneiras:
- **Sem ampliar o escopo (a que recomendo, dado o seu objetivo):** restringir a afirmação. Em vez de "o IDF atenua os efeitos da repetição dos metadados", dizer que *neste corpus, o termo aparece em metade dos registros, o IDF coincide com o piso do FTS5 e a ordenação é decidida por diferenças ínfimas*. Nenhum código novo é necessário.
- **Com escopo ampliado:** manter a afirmação geral e então a varredura de N (ou do df) passa a ser indispensável, porque é a evidência que a sustenta.

Se vocês escolherem a segunda opção, a varredura pode ser mínima: 4 ou 5 valores de N, adicionando registros neutros, uma consulta, só a condição A. Não precisa virar um novo fatorial.

## Resumo para o commit

| Item | Categoria |
|---|---|
| Declarar o piso 1e-6, o sinal invertido e que B e D são reimplementações | Indispensável |
| Declarar empates e o desempate por `id` (no texto ou no CSV) | Indispensável |
| Reformular a conclusão sobre o IDF como específica do corpus de N = 8 | Indispensável |
| Retirar "o IDF não altera o conjunto recuperado" como achado empírico | Indispensável |
| Registrar versões e hashes, comparar `score_fts5` com tolerância | Indispensável |
| Coluna `empatado` no CSV | Opcional |
| Varredura de N | Opcional se a conclusão for restringida; indispensável se for mantida em sentido geral |
| Pesos de coluna, remoção de duplicatas, reestruturação do CSV, consultas parametrizadas | Opcionais |

---

*Nota editorial (2026-12-17, ao preparar este arquivo):* esta classificação é uma **recomendação**. Gustavo e Gepetito ainda não decidiram entre restringir a afirmação sobre o IDF e mantê-la em sentido geral com varredura de N; o `README.md` deste diretório registra os itens como "pendentes no texto de apresentação" e a varredura como não adicionada ao experimento.
