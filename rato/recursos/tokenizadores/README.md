# Tokenizador operacional BGE-M3

O arquivo `bge-m3-80087bf-tokenizer.json` é o tokenizador usado pelo Arrumar para
medir e segmentar textos antes da vetorização. Não contém pesos do modelo nem
embeddings do corpus.

`tokenizador-origem.json` registra a origem, a revisão, o tamanho e o SHA-256,
além dos limites da comparação com o artefato do Ollama. O carregador em
`rato/scripts/segmentacao_vetorial.py` confere o hash antes de usar o arquivo.

O recurso foi transferido de `experimentos/arrumar-vetorial/tokenizadores/`
sem alterar seus bytes. A mudança de diretório não altera a política de
segmentação nem invalida os embeddings já produzidos.

A [ficha do modelo upstream](https://huggingface.co/BAAI/bge-m3) declara licença MIT.
O aviso MIT do [projeto upstream FlagEmbedding](https://github.com/FlagOpen/FlagEmbedding/blob/master/LICENSE)
é preservado em `LICENSE`. Os avisos específicos deste recurso permanecem
separados da licença GPL do código do Rato.
