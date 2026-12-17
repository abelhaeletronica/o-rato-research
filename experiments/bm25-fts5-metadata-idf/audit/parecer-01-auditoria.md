# Parecer 1 — Auditoria do experimento BM25 fatorial (FTS5)

*Emitido em 2026-12-17 em resposta à solicitação de Gustavo e Gepetito. Versão para publicação: caminhos locais e referências a materiais não publicados foram editados e marcados com `[…]`; o texto integral foi preservado localmente. Texto conforme emitido, salvo essas edições e a **errata** ao final. Na data da emissão, só o código havia sido recebido (colado na mensagem); o CSV de Gustavo e Gepetito ainda não estava acessível. Os pareceres 2 e 3 tratam do que veio depois.*

**Escopo e limite.** Só recebi o código, colado na mensagem. O `resultados_bm25_fatorial.csv` de vocês não está acessível no repositório nem no sistema de arquivos. Reexecutei o script em um diretório temporário `[…]` (SQLite 3.53.1, `python -I`), sem tocar nos originais.
- A execução é determinística: duas execuções produzem CSVs idênticos (md5 `7bab08c5…`, 160 linhas, 18 colunas).
- **Ainda é preciso comparar o CSV de vocês com esse** e registrar a versão do SQLite na documentação do experimento. A integridade (item 6) só fica fechada depois disso.

## Veredito

A implementação está correta e bem validada. O desenho tem **um problema sério**: o resultado central de uma das condições depende de um acidente numérico do corpus. As conclusões atuais precisam de reformulação antes da publicação.

## 1. Correção matemática e correspondência com o FTS5: OK

- A fórmula reproduz o `bm25()` nativo com tolerância de 1e-10, via `assert`, nas quatro combinações de tabela e consulta com IDF.
- Como o `assert` vale também para a tabela C (metadados `UNINDEXED`), os comprimentos obtidos pelo `fts5vocab` ficam validados nos dois índices.
- O script reproduz duas particularidades do FTS5: o IDF é limitado inferiormente a 1e-6 (`max(1e-6, …)`) e o sinal do score é invertido. Nenhuma das duas está documentada, e as duas precisam estar.
- **Lacuna:** as condições B e D (IDF=1) não têm referência nativa. Só são verificáveis por inspeção do código. Isso deve ser dito.

## 2. Substituir o IDF por 1: válido, com ressalvas

A substituição é um bom contrafactual de ablação, e o resultado diz respeito a essa fórmula, não ao FTS5 nativo. As ressalvas:
- Os tratamentos B e D são **implementação própria**, não uma configuração do FTS5. O texto deve chamá-los de "BM25 sem IDF (reimplementado)".
- O IDF=1 muda a escala dos scores, então comparar magnitudes entre as condições com e sem IDF não tem sentido. Só a ordenação pode ser comparada.

## 3. Desenho fatorial 2×2: o ponto crítico

**O IDF não "atenua". Ele zera.** Em A, o termo `memoria` aparece em 4 dos 8 registros (nos títulos de 1, 2 e 3, e no texto de 1 e 4). Logo df = N/2 e `log((8−4+.5)/(4+.5)) = log 1 = 0`, que o piso transforma em 1e-6.
- Todos os scores de A para `memoria` ficam na ordem de 1e-6.
- A ordem entre os registros restantes é decidida pelo piso e por diferenças de tf e de comprimento sobre uma quantidade desprezível.
- Isso é um caso-limite do piso do FTS5, não uma atenuação gradual.

Testei a sensibilidade acrescentando registros neutros, sem o termo (`sondagem_sensibilidade.py`):

| Registros neutros adicionais | Score do registro 1, consulta `memoria`, em A |
|---|---|
| 0 | −1,3e-6 |
| 1 | −0,26 |
| 8 | −1,30 |
| 40 | −2,89 |

Com 1 registro a mais, o "IDF atenuante" desaparece. A conclusão qualitativa sobre A depende de N = 8. Para sustentar a tese é preciso **variar N** ou o grau de repetição dos metadados, em vez de usar um único ponto.

Outros fatores de confusão:
- **Metadados não variam só o tf.** Indexá-los muda ao mesmo tempo o conjunto recuperável, o df, o comprimento dos registros e o comprimento médio. Os tokens constantes `md` e `referencia` (e `a`, `b`, … vindos do caminho) inflam todos os comprimentos e achatam a normalização de comprimento. O fator "metadados" é um pacote de mudanças, não uma variável isolada.
- **Registros duplicados.** Os registros 1 e 4 têm o mesmo texto, e os registros 3 e 5 também. Os empates exatos (2, 3 e 4 em A; 1 e 4 em C; 3 e 5 em C e D) são artefatos do corpus sintético.
- **Interação não testada.** O 2×2 tem 4 células por consulta e três consultas, sem repetição nem variação de corpus. É um estudo de caso determinístico, não um experimento fatorial no sentido estatístico. Não há inferência a fazer, então convém evitar o vocabulário de "efeito principal" e "interação" no sentido estatístico.

## 4. Uso do `fts5vocab`: adequado

- A tabela `instance` entrega uma linha por ocorrência, então `doc` é o rowid e a contagem de linhas por termo e documento dá o tf.
- O comprimento é a soma sobre as colunas **indexadas**, e é exatamente isso que o `bm25()` usa. Sua equivalência foi demonstrada pelo `assert`.
- Os comprimentos de A, por exemplo, são 12, 10, 10, 10, 8, 9, 9, 9.
- Fica implícito que `unicode61` remove diacríticos (`Memória` vira `memoria`). Isso vale registrar.

## 5. Consultas, ordenações e empates

- Os empates exatos são tratados com `(score, id)` no script. A ordem nativa de `ORDER BY bm25()` coincidiu nos casos testados, mas o SQLite **não garante** a ordem em empates. O desempate por id é escolha do script, não do FTS5.
- O CSV deveria marcar empates explicitamente, por exemplo com `rank_com_empate` ou `empatado=True`. Hoje o `rank` sugere uma ordem estrita que não existe.
- A consulta é construída por concatenação de string (`'"' + t + '"'`). Aqui é inofensivo, porque as consultas são fixas, mas ela não generaliza.
- O CSV tem uma linha por (registro × termo). Os campos `score`, `rank` e `score_fts5` repetem-se entre os termos de uma mesma consulta, e quem somar a coluna `score` conta em dobro. Registros não recuperados ficam com `score`, `rank` e `score_fts5` vazios, o que é coerente.

## 7. Avaliação da hipótese interpretativa

**O que os resultados demonstram**
- Indexar metadados altera o **conjunto** recuperado. Para `memoria`, os registros 2 e 3 só aparecem em A, por causa do título. É verdade por construção, mas a demonstração é limpa.
- Metadados mudam a **ordenação**. Em `memoria OR barro`, o registro 4 (título "Barro" mais texto) lidera em A, B e D, mas em C empata com o 1. *(Ver errata.)*
- O IDF, tal como implementado, **não distingue a coluna de origem** de uma ocorrência. Isso é verdadeiro.

**O que permanece hipótese ou é enunciado impreciso**
- **"O IDF não altera o conjunto" é uma tautologia.** `MATCH` é booleano e o IDF só entra no ranking. O resultado é verdadeiro, mas não é empírico. Apresentá-lo como achado seria uma fraqueza.
- **"O IDF pode atenuar efeitos da repetição" não está demonstrado.** Em A, o IDF anula o sinal no caso-limite descrito acima. Um mecanismo de atenuação só se sustenta se for mostrado em mais de um N ou grau de repetição.
- **O tf e o comprimento também não distinguem coluna.** Só o IDF é discutido, mas o `bm25()` sem pesos trata todas as colunas igualmente. O remédio nativo, pesos por coluna, não foi considerado. Como teste rápido, `bm25(t,0,0,0,1)` em A faz os registros 2 e 3 (match só no título) receberem score 0 e deixa o registro 4 acima do 1. Esse contraponto enfraquece a ideia de que a única saída é excluir os metadados do índice, e vale citá-lo.

## Correções indispensáveis antes da publicação

1. Reformular o resultado de A como **efeito do piso 1e-6 com df = N/2**. Acrescentar uma varredura de N ou do df, como a acima, para mostrar o padrão em vez de um ponto isolado.
2. Declarar o piso do IDF, o sinal invertido e o fato de que B e D são reimplementações sem validação nativa.
3. Marcar os empates no CSV e explicitar que o desempate por id é decisão do script.
4. Retirar "o IDF não altera o conjunto" como achado empírico, ou apresentá-lo como propriedade lógica de `MATCH`.
5. Comparar o CSV de vocês com a saída reproduzida e registrar a versão do SQLite e do Python.

*(Ver o parecer 4 sobre a reclassificação dos itens 1 e 3.)*

## Melhorias recomendáveis

- Incluir a condição com **pesos de coluna** (`bm25(t, w…)`) como terceiro nível ou como controle.
- Remover os registros duplicados, ou justificá-los como construção deliberada de empates.
- Separar os componentes do pacote "metadados" (título, caminho, tipo), ao menos indicando que `md` e `referencia` são tokens constantes.
- Mudar a estrutura do CSV para uma linha por (consulta × registro), com colunas por termo.
- Usar consultas parametrizadas.

## Limitações a explicitar ao relatar o experimento

- O corpus é sintético, com N = 8 e 3 consultas, e não há generalização estatística.
- As conclusões valem para FTS5 BM25 com k1 = 1,2 e b = 0,75, e para o tokenizador `unicode61` com remoção de diacríticos. Também valem para um esquema em que os metadados duplicam termos do corpo.
- Não se avalia relevância, só a mecânica da pontuação.
- Não há avaliação sobre o corpus real do Rato, então a validade ecológica não foi testada.

---

## Errata (registrada ao preparar este arquivo, 2026-12-17)

Na seção 7, o texto emitido diz que em `memoria OR barro` o registro 4 "lidera em A, B e D, mas em C empata com o 1". Isso está **incorreto para D**: em D os registros 1 e 4 também empatam exatamente (score −1,8274760383386581; ver `supplementary/empates.csv`). O correto é: o registro 4 lidera o registro 1 em **A e B** (onde os metadados indexados lhe dão `barro` duas vezes), e os dois empatam em **C e D** (sem metadados). A conclusão geral da seção — metadados alteram a ordenação — não muda; o exemplo, sim, fica ainda mais limpo, porque o empate em C e D é desfeito em A e B.

**Inserções editoriais.** Este arquivo reproduz o parecer a partir da conversa. Além da errata acima, foram inseridos três marcadores que não constavam do texto emitido: a referência `(sondagem_sensibilidade.py)` na seção 3, "(Ver errata.)" na seção 7 e "(Ver o parecer 4 sobre a reclassificação dos itens 1 e 3.)" após as correções indispensáveis. Os pareceres 2, 3 e 4 trazem, cada um, uma nota editorial final com o mesmo propósito.
