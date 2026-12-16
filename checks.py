"""Local acceptance. No generated Python or model-selected commands are run."""
import ast
import itertools
import json
import re
from pathlib import Path
from batch import select_batch

ROOT=Path(__file__).resolve().parent

def oracle(items,limit):
    def valid(group):
        return all(i["agent"]!=j["agent"] and
                   set(map(str.casefold,i["files"])).isdisjoint(map(str.casefold,j["files"]))
                   for i,j in itertools.combinations(group,2))
    return min((-sum(t["priority"] for t in group), -n, sorted(t["id"] for t in group))
               for n in range(min(len(items),limit)+1)
               for group in itertools.combinations(items,n) if valid(group))[2]

def require(ok,msg):
    if not ok:
        raise ValueError(msg)

def check_cases(cases):
    require(isinstance(cases,list) and len(cases)==5,"expected exactly five cases")
    seen=set()
    covered=set()
    for c in cases:
        require(isinstance(c,dict) and set(c)=={"name","tasks","limit","expected"},"invalid case keys")
        ts,n=c["tasks"],c["limit"]
        require(type(n) is int and 0<=n<=12 and isinstance(ts,list) and len(ts)<=3,"bad limit or count")
        require(isinstance(c["name"],str) and c["name"].isascii() and c["name"] not in seen,"name")
        seen.add(c["name"])
        for t in ts:
            require(isinstance(t,dict) and set(t)=={"id","agent","files","priority"},"invalid task keys")
            require(type(t["priority"]) is int and 1<=t["priority"]<=100,"priority")
            require(all(isinstance(t[k],str) and t[k] for k in ("id","agent")) and t["id"].isascii(),"id")
            require(isinstance(t["files"],list) and all(isinstance(f,str) and f for f in t["files"]),"files")
        require(len({t["id"] for t in ts})==len(ts),"duplicate id")
        win=oracle(ts,n)
        require(c["expected"]==win==select_batch(ts,n),f"{c['name']} expected {win}")
        if n==0 and ts:
            covered.add("zero")
        if n>0:
            for a,b in itertools.combinations(ts,2):
                if a["agent"]==b["agent"] and a["priority"]==b["priority"]:
                    covered.add("same")
                if any(x!=y and x.casefold()==y.casefold() for x in a["files"] for y in b["files"]):
                    covered.add("case")
        if len(win)==2:
            pair=[t["priority"] for t in ts if t["id"] in win]
            for t in ts:
                if t["id"] not in win:
                    if max(pair)<t["priority"]<sum(pair):
                        covered.add("trap")
                    if t["priority"]==sum(pair):
                        covered.add("count")
    require(len(covered)==5,"missing scenarios "+str(sorted({"trap","count","case","same","zero"}-covered)))
    return cases

def verify(job,answer):
    require(0<len(answer)<65536,"bad output size")
    kind=job["check"]
    if kind=="cases":
        obj=check_cases(json.loads(answer))
        return json.dumps(obj,ensure_ascii=False,indent=2)+"\n"
    if kind in ("catalog","optimizer","boundary"):
        obj=json.loads(answer)
        compare(obj,demo_expected(kind))
        return json.dumps(obj,ensure_ascii=False,indent=2)+"\n"
    if kind=="exact_json":
        obj=json.loads(answer)
        require(json.dumps(obj,sort_keys=True)==json.dumps(job["expected"],sort_keys=True),"incorrect JSON")
        return json.dumps(obj,ensure_ascii=False,indent=2)+"\n"
    if kind in ("batch","usage"):
        path=ROOT/("batch.py" if kind=="batch" else "metrics.py")
        require(ast.dump(ast.parse(answer))==ast.dump(ast.parse(path.read_text(encoding="utf8"))),
                "new code needs review")
        return path.read_text(encoding="utf8")
    raise ValueError("unknown check")

# A local reference implementation, kept out of the model prompts.
TABLE = [('a','h',2,5,'R'),('b','h',3,7,'B'),('c','c',3,8,'R'),
         ('d','c',4,9,'B'),('e','r',1,2,'R'),('f','r',2,4,'B'),
         ('g','r',3,8,'G'),('i','h',1,1,'G'),('j','c',2,5,'G')]
ITEMS=[dict(zip(('id','slot','cost','points','set'),t)) for t in TABLE]

def tier(score):
    return 'N' if score<15 else 'R' if score<23 else 'S'

def optimum(items):
    slots=[[None]+[i for i in items if i["slot"]==s] for s in 'hcr']
    choices=[]
    for group in itertools.product(*slots):
        loadout=[i for i in group if i]
        counts=[sum(i['set']==s for i in loadout) for s in 'RBG']
        score=sum(i['points'] for i in loadout)+[0,0,3,8][max(counts)]
        choices.append((-score,sum(i['cost'] for i in loadout),''.join(sorted(i['id'] for i in loadout))))
    rows=[]
    for budget in range(4,10):
        neg,_,ids=min(t for t in choices if t[1]<=budget)
        rows.append(dict(budget=budget,ids=ids,score=-neg,tier=tier(-neg)))
    return rows

def compare(obj,expected):
    if json.dumps(obj,sort_keys=True)!=json.dumps(expected,sort_keys=True):
        if isinstance(obj,list) and isinstance(expected,list):
            for i,(a,b) in enumerate(zip(obj,expected)):
                if a!=b:
                    raise ValueError(f"review row {i+1}, incorrect values; recompute all rows")
        raise ValueError("check JSON keys, length, types and order")
    
def demo_expected(kind):
    return {"catalog":ITEMS,"optimizer":optimum(ITEMS),
            "boundary":[dict(score=s,tier=tier(s)) for s in (14,15,16,22,23,24)]}[kind]
