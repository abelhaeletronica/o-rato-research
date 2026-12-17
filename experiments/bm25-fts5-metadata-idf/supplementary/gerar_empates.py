#!/usr/bin/env python3
"""Derive a table of exact ties from a results CSV of the BM25 experiment.

The `rank` column of the experiment CSV orders records by (score, id): ties are
broken by id, a choice of the script, not of SQLite. This script does not alter
the CSV; it lists, for every (config, query), the groups of retrieved records
whose `score` (the ranking basis) is exactly equal.
Usage: python3 -I gerar_empates.py results.csv > empates.csv
"""
import csv, sys
from collections import defaultdict

rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8", newline="")))
groups = defaultdict(lambda: defaultdict(set))
for r in rows:
    if r["score"]:
        groups[(r["config"], r["query"])][float(r["score"])].add(int(r["id"]))
w = csv.writer(sys.stdout, lineterminator="\n")
w.writerow(["config", "query", "tie_group_size", "ids", "score", "ranks_assigned_by_id_tiebreak"])
rank_of = {(r["config"], r["query"], int(r["id"])): r["rank"] for r in rows if r["rank"]}
for (cfg, q), by_score in sorted(groups.items()):
    for score, ids in sorted(by_score.items()):
        if len(ids) > 1:
            ids = sorted(ids)
            w.writerow([cfg, q, len(ids), " ".join(map(str, ids)), repr(score),
                        " ".join(rank_of[(cfg, q, i)] for i in ids)])
