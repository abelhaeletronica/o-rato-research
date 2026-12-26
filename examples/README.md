# Reproducible offline examples

1. `01-from-document-to-interpretation/run.py` imports, approves and indexes a
   synthetic source, then generates structured raw readings with simulated inference.
2. `02-interrupted-interpretation/run.py` interrupts a simulated reading and resumes
   from canonical records without regenerating the first completed part.
3. `03-finding-and-its-mediations/run.py` compares real FTS5 lexical retrieval and
   handcrafted 1024-dimensional vectors in the current flexible JSONL contract.

Run each script with Python from the package root. Optional `--workdir` retains
its outputs in a new or empty directory. Each example creates a separate library
and blocks network access. The documents are original synthetic material under
`LICENSE-DATA`. The examples do not evaluate semantic accuracy or a live model.
