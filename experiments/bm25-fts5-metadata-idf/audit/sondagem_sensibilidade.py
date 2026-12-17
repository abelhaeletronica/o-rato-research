#!/usr/bin/env python3
"""Audit probe (not part of the published experiment).

Checks, against native SQLite FTS5: (1) tie order of ORDER BY bm25(); (2) how the
IDF floor in configuration A depends on N, by adding neutral records;
(3) per-column weights, bm25(t, 0, 0, 0, 1). Evidence for the first audit opinion.
Usage: python3 -I sondagem_sensibilidade.py ../original/experimento_bm25_fatorial.py
"""
import importlib.util, sqlite3, sys
from collections import Counter

spec = importlib.util.spec_from_file_location("exp", sys.argv[1])
exp = importlib.util.module_from_spec(spec); spec.loader.exec_module(exp)
ROWS = exp.ROWS

def make(indexed, extra=0):
    db = sqlite3.connect(":memory:")
    cols = ", ".join(x + ("" if indexed else " UNINDEXED") for x in ("titulo", "caminho", "tipo"))
    db.execute(f'CREATE VIRTUAL TABLE t USING fts5({cols}, texto, tokenize="unicode61")')
    db.executemany("INSERT INTO t VALUES (?,?,?,?)", ROWS)
    for k in range(extra):
        db.execute("INSERT INTO t VALUES (?,?,?,?)", (f"Outro{k}", f"z{k}.md", "referencia", "texto neutro sobre outro assunto"))
    return db

print("SQLite", sqlite3.sqlite_version)
print("--- native order and ties")
for ind in (True, False):
    db = make(ind)
    for q in ('"memoria"', '"memoria" OR "vidro"'):
        print(ind, q, db.execute("SELECT rowid, bm25(t) FROM t WHERE t MATCH ? ORDER BY bm25(t)", (q,)).fetchall())
print("--- sensitivity to N (neutral records added), config A, query memoria")
for extra in (0, 1, 2, 8, 40):
    db = make(True, extra)
    print("N =", len(ROWS) + extra, db.execute("SELECT rowid, bm25(t) FROM t WHERE t MATCH ? ORDER BY bm25(t)", ('"memoria"',)).fetchall())
print("--- column weights, config A: bm25(t, 0, 0, 0, 1)")
db = make(True)
for q in ('"memoria"', '"memoria" OR "vidro"'):
    print(q, db.execute("SELECT rowid, bm25(t,0,0,0,1) FROM t WHERE t MATCH ? ORDER BY bm25(t,0,0,0,1)", (q,)).fetchall())
print("--- token counts per record, config A")
db = make(True); db.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, instance)")
print(dict(sorted(Counter(d for _, d in db.execute("SELECT term, doc FROM v")).items())))
