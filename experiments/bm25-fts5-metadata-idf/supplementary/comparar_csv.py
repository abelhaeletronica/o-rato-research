#!/usr/bin/env python3
"""Compare two results CSVs of the BM25 experiment field by field.

Every column is compared for exact equality, except `score_fts5` (the value
returned by SQLite's native bm25()), which is compared as a distance in ULPs.
Usage: python3 -I comparar_csv.py A.csv B.csv [--max-ulp 2]
Exit status 0 if the files agree under that criterion, 1 otherwise.
"""
import csv, struct, sys

def load(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))

def ulp(a, b):
    ia = struct.unpack("<q", struct.pack("<d", a))[0]
    ib = struct.unpack("<q", struct.pack("<d", b))[0]
    return abs(ia - ib)

def main(argv):
    max_ulp = 2
    if "--max-ulp" in argv:
        i = argv.index("--max-ulp"); max_ulp = int(argv[i + 1]); del argv[i:i + 2]
    a, b = load(argv[1]), load(argv[2])
    if len(a) != len(b) or list(a[0]) != list(b[0]):
        print("DIFFERENT STRUCTURE:", len(a), len(b)); return 1
    exact, tolerant, over = 0, {}, 0
    for ra, rb in zip(a, b):
        for k in ra:
            if ra[k] == rb[k]:
                continue
            if k == "score_fts5" and ra[k] and rb[k]:
                d = ulp(float(ra[k]), float(rb[k])); tolerant[d] = tolerant.get(d, 0) + 1
                over += d > max_ulp
            else:
                exact += 1
    print(f"rows: {len(a)}  columns: {len(a[0])}  cells: {len(a) * len(a[0])}")
    print(f"divergent cells outside score_fts5 (exact criterion): {exact}")
    print(f"divergent score_fts5 cells by ULP distance: {tolerant or 'none'}")
    ok = exact == 0 and over == 0
    print(f"RESULT: {'AGREE' if ok else 'DISAGREE'} (score_fts5 tolerance: {max_ulp} ULP)")
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main(sys.argv))
