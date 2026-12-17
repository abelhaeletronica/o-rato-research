# Parecer complementar 1 — Integridade dos arquivos originais

*Emitido em 2026-12-17, após Gustavo e Gepetito informarem o MD5 do CSV original (`e7b32c0304f51b9e89a872c98afd6c6c`), diferente do obtido na primeira execução independente. Versão para publicação: caminhos locais e referências a materiais não publicados foram editados e marcados com `[…]`; o texto integral foi preservado localmente. Texto conforme emitido, salvo essas edições.*

**A divergência não vem de diferença de implementação, serialização ou ordenação. Vem de a minha comparação ter sido feita com um arquivo que não é o que Gepetito hasheou.** Os hashes de vocês não correspondem a nenhum arquivo que eu consiga examinar.

## O que existe no disco

Encontrei três arquivos na máquina de Gustavo, em uma pasta de testes local `[…]` e em outra pasta local `[…]`, nenhum alterado por mim:
- `[pasta de testes]/experimento_bm25_fatorial.py`
- `[pasta de testes]/resultados_bm25_fatorial.csv`
- `[outra pasta]/experimento_bm25_fatorial.py`

| Arquivo | Tamanho | MD5 |
|---|---|---|
| CSV na pasta de testes | 24.751 bytes | `7bab08c5be04980b8c915f28e6c38e22` |
| CSV reproduzido por mim | 24.751 bytes | `7bab08c5be04980b8c915f28e6c38e22` |
| CSV declarado por Gepetito | 24.731 bytes | `e7b32c0304f51b9e89a872c98afd6c6c` |

- **Os dois scripts encontrados são byte a byte idênticos** (`c623821f…`, 3.281 bytes).
- **O CSV da pasta de testes é idêntico ao que gerei** (`diff` com zero linhas, SHA-256 `f6836fd5…`). Reexecutar esse script no meu ambiente (Python 3.12.13, SQLite 3.53.1) reproduz exatamente esse hash.
- O script colado na primeira mensagem difere do arquivo encontrado apenas por uma linha de comentário (`# Corpus sintético…`) que omiti ao copiar. A diferença é funcionalmente nula.

## Sobre o arquivo de Gepetito

O CSV que Gepetito descreve tem **20 bytes a menos** e outro hash. Sem esse arquivo, não consigo dizer o que o diferencia. Sei duas coisas:
- Ele **não é** o arquivo da pasta de testes (24.751 bytes, hash diferente).
- Tampouco é consequência de CRLF: seriam 161 bytes a mais, não 20 a menos.

**Não é possível atribuir a divergência a versões, precisão numérica ou outra causa**, porque o arquivo de Gepetito não está em minhas mãos. Posso listar hipóteses (versão do SQLite que formate floats de outro modo, versão alterada do script, edição posterior, ausência de newline final), mas nenhuma é testável agora, e prefiro não escolher uma.

Os registros de data e hora dos arquivos `[omitidos]` são consistentes com uma geração local normal (CSV gerado depois do script).

## Como fechar a questão

1. **Enviar o arquivo** de Gepetito, e eu faço o `diff` linha a linha e coluna a coluna.
2. **Pedir a Gepetito** `wc -c`, `wc -l`, `sqlite3 --version`, `python -V` e as primeiras 3 linhas do CSV.
3. **Regenerar o CSV a partir do script** no ambiente de Gepetito e comparar com `7bab08c5…`.

## Antes do commit

Os arquivos da pasta de testes estão íntegros e reproduzíveis. Por isso não há impedimento técnico para o commit. Mas, enquanto a divergência com o arquivo de Gepetito estiver sem explicação, recomendo commitar **somente** os arquivos dessa pasta e registrar na documentação e no repositório o hash deles (`7bab08c5…` / `f6836fd5…`), a versão do SQLite (3.53.1) e a do Python (3.12.13).

---

*Nota editorial (2026-12-17, ao preparar este arquivo):* este parecer foi superado pelo parecer 3, que comparou o CSV de Gepetito.
