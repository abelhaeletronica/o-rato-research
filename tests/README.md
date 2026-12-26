# Testes automatizados

Execute a partir da raiz do repositório, com o ambiente Python do Rato:

```sh
PYTHONPATH=rato/scripts ~/.venvs/o-rato/bin/python -B -m unittest discover -s tests
```

A suíte usa `unittest`. Os módulos operacionais ficam em `rato/scripts/`.
A descoberta acrescenta esta pasta ao caminho de imports para os auxiliares e
fixtures compartilhados. `indices_historicos.py` contém suporte a cenários
históricos de teste e não faz parte da execução operacional.

Relatórios e evidências históricas ficam em `auditorias/`. Estudos exploratórios
ficam em `experimentos/`. Os testes com dados ou serviços opcionais podem indicar
explicitamente sua ausência. O tokenizador operacional fixado por hash fica em
`rato/recursos/tokenizadores/`.

A integração com `rato-infrastructure` continua recebendo
`RATO_SCRIPTS_TEST_PATH=<raiz>/rato/scripts`; essa variável aponta para o código.
A suíte da infraestrutura permanece no repositório da infraestrutura.

A classe `TestMontagemF1` em `test_montagem_historica_roer.py` confere a montagem contra o experimento privado
`experimentos/roer-chunks-2026-12-13`. Esses três testes são marcados como
não executados quando o acervo não está presente, inclusive na cópia exportável.
A suíte local completa continua executando essa comparação histórica.
