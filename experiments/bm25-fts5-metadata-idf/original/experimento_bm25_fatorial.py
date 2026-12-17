import sqlite3, math, csv
from pathlib import Path
from collections import Counter

# Corpus sintético: mesmos registros em todos os tratamentos.
ROWS = [
 ('Memória e desejo','a.md','referencia','A memória se inscreve no barro'),
 ('Memória e desejo','a.md','referencia','A argila seca lentamente'),
 ('Memória e desejo','a.md','referencia','O vidro apresenta transparência'),
 ('Barro','b.md','referencia','A memória se inscreve no barro'),
 ('Vidro','c.md','referencia','O vidro apresenta transparência'),
 ('Terra','d.md','referencia','A terra pode ser compactada'),
 ('Cerâmica','e.md','referencia','A queima transforma a argila'),
 ('Arquitetura','f.md','referencia','A construção envolve trabalho coletivo'),
]
QUERIES = [('memoria',), ('memoria','barro'), ('memoria','vidro')]
K1, B = 1.2, .75

def run():
    db = sqlite3.connect(':memory:')
    print('SQLite', sqlite3.sqlite_version)
    output = []
    for table, indexed, labels in [('a',True,('A','B')),('c',False,('C','D'))]:
        cols = ', '.join(x + ('' if indexed else ' UNINDEXED') for x in ('titulo','caminho','tipo'))
        db.execute(f'CREATE VIRTUAL TABLE {table} USING fts5({cols}, texto, tokenize="unicode61")')
        db.executemany(f'INSERT INTO {table} VALUES (?,?,?,?)', ROWS)
        db.execute(f'CREATE VIRTUAL TABLE v{table} USING fts5vocab({table}, instance)')
        counts = {i:Counter() for i in range(1,len(ROWS)+1)}
        for term, doc in db.execute(f'SELECT term, doc FROM v{table}'):
            counts[doc][term] += 1
        lengths = {i:sum(c.values()) for i,c in counts.items()}
        avg = sum(lengths.values())/len(ROWS)
        for terms in QUERIES:
            query = ' OR '.join('"'+t+'"' for t in terms)
            native = dict(db.execute(f'SELECT rowid,bm25({table}) FROM {table} WHERE {table} MATCH ?', (query,)))
            df = {t:sum(c[t]>0 for c in counts.values()) for t in terms}
            idf = {t:max(1e-6,math.log((len(ROWS)-df[t]+.5)/(df[t]+.5))) for t in terms}
            for use_idf,label in zip((True,False),labels):
                scores = {}
                for i in native:
                    scores[i] = -sum((idf[t] if use_idf else 1)*counts[i][t]*(K1+1)/(counts[i][t]+K1*(1-B+B*lengths[i]/avg)) for t in terms)
                    if use_idf: assert math.isclose(scores[i],native[i],rel_tol=1e-10,abs_tol=1e-12), (i,scores[i],native[i])
                order = sorted(scores,key=lambda i:(scores[i],i))
                print(label,query,[(i,round(scores[i],8)) for i in order])
                for i in counts:
                    for t in terms:
                        output.append(dict(config=label,query=query,id=i,titulo=ROWS[i-1][0],texto=ROWS[i-1][3],metadados_indexados=indexed,usa_idf=use_idf,recuperado=i in native,termo=t,tf=counts[i][t],df=df[t],idf_calculado=idf[t],idf_aplicado=idf[t] if use_idf else 1,comprimento=lengths[i],comprimento_medio=avg,score=scores.get(i),rank=order.index(i)+1 if i in native else None,score_fts5=native.get(i)))
    path=Path(__file__).with_name('resultados_bm25_fatorial.csv')
    with path.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(output[0])); w.writeheader(); w.writerows(output)
    print('CSV:',path)
if __name__=='__main__': run()
