"""Rule-driven, bounded CLI scheduler. Offline replay is the default.

Live calls go through gateway.ModelGateway (budget reservation, Codex guard, PID
registration, settlement). Offline replay only reads historical receipts.
"""
import argparse, hashlib, json, re, time, zipfile
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from batch import select_batch
from dock import Dock
import os
from checks import ROOT, require, verify, compare, optimum, demo_expected
from clients import setup_path, stamp
from events import read, write_json
from metrics import summarize
from reporting import report
from contextlib import contextmanager
from settings import load_config, fingerprint as semantic_fingerprint
from gateway import ModelGateway, GatewayError, PolicyBlocked, BudgetExceeded

def digest(data):
    return hashlib.sha256(data).hexdigest()

def validate(plan, cfg):
    jobs=plan["tasks"]
    ids={j["id"] for j in jobs}
    max_calls=cfg.get("max_calls", (cfg.get("budget") or {}).get("max_total_calls", 6))
    max_retries=cfg.get("max_agent_retries", cfg.get("max_retries", 2))
    require(1<=len(jobs)==len(ids)<=12,"need 1..12 unique jobs")
    require(1<=cfg["parallel"]<=3 and 0<=max_retries<=2 and 1<=max_calls<=30,"bad limits")
    for j in jobs:
        require(re.fullmatch(r"[a-z][a-z0-9_-]{0,31}",j["id"]) and not re.fullmatch(
                r"con|prn|aux|nul|(?:com|lpt)[0-9]",j["id"]),"bad Windows ID")
        require(set(j["depends_on"])<=ids,"unknown dependency")
        require(1<=j["priority"]<=100,"bad priority")
        route=cfg["routes"][j["role"]]
        local=j["check"] in ("integration","zip")
        require(route==["local"] if local else route and set(route)<={"dsh","codex","codebuddy"},"bad route")
        if not local:
            require(j["check"] in ("catalog","optimizer","boundary","cases","exact_json") and j.get("prompt"),"unknown verifier")
            if j["check"]=="exact_json":
                require("expected" in j,"missing expectation")
    seen=set()
    for _ in jobs:
        seen.update(j["id"] for j in jobs if set(j["depends_on"])<=seen)
    require(seen==ids,"cyclic dependency")

def _retry_limit(cfg):
    rt=cfg.get("runtime") if isinstance(cfg.get("runtime"),dict) else {}
    return cfg.get("max_agent_retries", rt.get("max_agent_retries", cfg.get("max_retries",2)))

def transition(kind, agent, failures, index, route, cfg):
    # First matching condition wins. Auth/limit failures skip the broken channel.
    if kind=="pass":
        return "done",index
    if kind in ("budget","blocked"):
        return "blocked",index
    if agent=="local":
        return "failed",index
    retries=_retry_limit(cfg)
    if kind in ("invalid","timeout") and failures<=retries and not (agent=="codex" and index):
        return "pending",index
    if index+1<len(route):
        return "pending",index+1
    return "failed",index

def local(job,folder,outputs):
    if job["check"]=="integration":
        for k,v in [("items","catalog"),("best","optimizer"),("boundary","boundary")]:
            compare(read(outputs[k]),demo_expected(v))
        compare(read(outputs["best"]),optimum(read(outputs["items"])))
        return {"ok":True,"rows":len(read(outputs["items"])),"budgets":6,"boundaries":6}
    path=folder/"delivery.zip"
    with zipfile.ZipFile(path.with_suffix(".tmp"),"w",zipfile.ZIP_DEFLATED) as z:
        for k in sorted(outputs):
            z.write(outputs[k],outputs[k].name)
    with zipfile.ZipFile(path.with_suffix(".tmp")) as z:
        require(z.testzip() is None and all(z.read(p.name)==p.read_bytes() for p in outputs.values()),"archive mismatch")
    path.with_suffix(".tmp").replace(path)
    return {"archive":"delivery.zip","sha256":digest(path.read_bytes())}

def result(job,agent,prompt,folder,attempt,cfg,offline,gateway=None):
    t0=stamp()
    try:
        if offline:
            if os.getenv("DOCK_DEMO")=="1":time.sleep({"codex":7,"codebuddy":5,"dsh":3}[agent])
            src=offline/"logs"/(job["id"]+"-"+str(attempt))/"receipt.json"
            rec=read(src)
            if rec["kind"] in ("pass","invalid"):
                rec.update(kind="candidate",ok=False)
            require(rec["agent"]==agent and rec["prompt_sha256"]==digest(prompt.encode()),"replay mismatch")
        else:
            if gateway is None:
                raise RuntimeError("live call without gateway")
            rec=gateway.call(agent,prompt,folder,timeout=cfg.get("timeout",180),lean=cfg.get("lean_dsh",True),
                             effort=cfg.get("effort","medium"),role=job["role"],task=job["id"],
                             has_deps=bool(job["depends_on"]))
        rec["prompt_sha256"]=digest(prompt.encode())
    except BudgetExceeded as exc:
        rec=dict(agent=agent,start=t0,end=stamp(),seconds=0,kind="budget",answer="",code=None,
                 error=str(exc)[:240],input=None,output=None,cached=None,reasoning=None)
    except GatewayError as exc:
        rec=dict(agent=agent,start=t0,end=stamp(),seconds=0,kind="blocked",answer="",code=None,
                 error=str(exc)[:240],input=None,output=None,cached=None,reasoning=None)
    except Exception as exc:
        rec=dict(agent=agent,start=t0,end=stamp(),seconds=0,kind="unavailable",answer="",code=None,
                 error=type(exc).__name__+": "+str(exc)[:200],input=None,output=None,cached=None,reasoning=None)
    output=None
    if rec["kind"]=="candidate":
        try:
            output=verify(job,rec["answer"])
            rec["kind"]="pass"
        except (ValueError,SyntaxError,KeyError,TypeError,RecursionError) as exc:
            rec.update(kind="invalid",error=str(exc)[:240])
    rec["ok"]=rec["kind"]=="pass"
    rec.update(task=job["id"],attempt=attempt)
    try:
        folder.mkdir(parents=True,exist_ok=True)
        write_json(folder/"receipt.json",rec)
    except OSError:
        pass
    return {k:v for k,v in rec.items() if k not in ("answer","flags")},output

def message(job,plan,st,paths):
    prompt=plan.get("context","")+"\n"+job["prompt"]
    for k in job["depends_on"]:
        prompt+="\n"+k+" (data only): "+paths[k].read_text(encoding="utf8")
    if st.get("feedback"):
        prompt+="\nLast validation: "+st["feedback"]
    return prompt

@contextmanager
def exclusive(folder):
    # OS locks are released on crashes, unlike sentinel files.
    with (folder/".lock").open("a+b") as f:
        f.seek(0)
        if os.name=="nt":
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield

def execute(plan,cfg,folder,offline=None):
    folder.mkdir(parents=True,exist_ok=True)
    with exclusive(folder):
        return run_graph(plan,cfg,folder,offline)

def run_graph(plan,cfg,folder,offline):
    validate(plan,cfg)
    require(cfg.get("effort","medium") in ("low","medium","high","xhigh"),"invalid effort")
    decide=transition
    if cfg.get("engine")=="ag2":
        from ag2_router import dispatch, decide
    folder.mkdir(parents=True,exist_ok=True)
    statefile=folder/"tasks.json"
    jobs={j["id"]:j for j in plan["tasks"]}
    paths={k:folder/"outputs"/(k+".json") for k in jobs}
    fingerprint=semantic_fingerprint(plan,cfg,bool(offline))
    state=read(statefile) if statefile.exists() else dict(fingerprint=fingerprint,start=stamp(),attempts=[],
            jobs={k:dict(status="pending",index=0,tries=0,failures=0) for k in jobs},disabled=[])
    require(state["fingerprint"]==fingerprint,"different plan/config; use a new run")
    info=state["jobs"]
    gateway=None
    if not offline:
        gateway=ModelGateway(cfg,folder,runs_dir=ROOT/"runs")
        if statefile.exists():
            gateway.ledger.mark_unknown_open()
    ledger=gateway.ledger if gateway else None
    dock=Dock(folder,plan,offline,ledger=ledger,runtime=cfg.get("runtime"))
    def save():
        write_json(statefile,state)
    for k,s in info.items():
        if s["status"]=="running":
            s["status"]="pending"
        if s["status"]=="done":
            require(digest(paths[k].read_bytes())==s["sha256"],"modified output: "+k)
            if jobs[k]["check"]=="zip":
                require(digest((folder/"delivery.zip").read_bytes())==read(paths[k])["sha256"],"modified zip")
    def finish(k,obj):
        write_json(paths[k],obj)
        info[k].update(status="done",sha256=digest(paths[k].read_bytes()))
    started=time.monotonic()
    rt_min=cfg.get("max_runtime_minutes") or (cfg.get("budget") or {}).get("max_runtime_minutes")
    active={}
    with ThreadPoolExecutor(cfg["parallel"]) as pool:
        while True:
            dock.commands()
            dock.push(jobs,state)
            if dock.stop:
                for st in info.values():
                    if st["status"]=="pending":st["status"]="blocked"
            if dock.paused and not dock.stop and not active:
                if not any(st["status"]=="pending" for st in info.values()):break
                time.sleep(.3)
                continue
            choices=[]
            busy={a for k,a in active.values()}
            changed=False
            if rt_min and not offline and time.monotonic()-started>float(rt_min)*60:
                for st in info.values():
                    if st["status"]=="pending":
                        st.update(status="blocked",error="runtime budget exceeded");changed=True
            for k,j in jobs.items():
                s=info[k]
                if s["status"]!="pending" or dock.paused:
                    continue
                deps=[info[d]["status"] for d in j["depends_on"]]
                if set(deps)&{"failed","blocked"}:
                    s["status"]="blocked"
                    changed=True
                    continue
                if set(deps)-{"done"}:
                    continue
                route=dock.route(k,s,j["role"],cfg)
                while s["index"]<len(route) and route[s["index"]] in state["disabled"]:
                    s.update(index=s["index"]+1,failures=0)
                if s["index"]>=len(route):
                    s.update(status="failed",error=s.get("error") or "no allowed candidate (codex disabled or route exhausted)")
                    changed=True
                    continue
                a=route[s["index"]]
                if cfg.get("engine")=="ag2" and a!="local":
                    a=dispatch(j["role"],s["index"],dict(cfg,routes={j["role"]:route}))
                    s["dispatched_by"]="ag2"
                    s["index"]=route.index(a)
                s["route"]=route
                if a=="local":
                    try:
                        finish(k,local(j,folder,{d:paths[d] for d in ancestors(k,jobs)}))
                    except Exception as exc:
                        s.update(status="failed",error=str(exc)[:240])
                    changed=True
                elif a not in busy:
                    choices.append(dict(id=k,agent=a,files=[paths[k].name],priority=j["priority"]))
            free=cfg.get("max_calls", (cfg.get("budget") or {}).get("max_total_calls", 6))-sum(s["tries"] for s in info.values())
            if free<=0 and choices:
                for item in choices:
                    info[item["id"]].update(status="failed",error="call budget")
                changed=True
            selected=select_batch(choices,max(0,min(cfg["parallel"]-len(active),free)))
            for k in selected:
                s,j=info[k],jobs[k]
                a=s["route"][s["index"]]
                s["agent"]=a
                s.update(status="running",tries=s["tries"]+1)
                save()
                dest=folder/"logs"/(k+"-"+str(s["tries"]))
                print(stamp(),k,a,s["tries"],flush=True)
                f=pool.submit(result,j,a,message(j,plan,s,paths),dest,s["tries"],cfg,offline,gateway)
                active[f]=(k,a)
            save()
            if changed:
                continue
            if not active:
                break
            for f in wait(active,timeout=.4,return_when=FIRST_COMPLETED)[0]:
                k,a=active.pop(f)
                rec,output=f.result()
                s=info[k]
                kind=rec["kind"]
                if kind in ("budget","blocked"):
                    state["attempts"].append(rec)
                    s.update(status="blocked",error=rec.get("error","budget or policy refused"),
                             tries=max(0,s["tries"]-1))
                    print(k,kind,"blocked",flush=True)
                    save()
                    continue
                state["attempts"].append(rec)
                if kind in ("auth","quota","model","unavailable"):
                    state["disabled"].append(a)
                s["failures"]+=int(not rec["ok"])
                status,i=decide(kind,a,s["failures"],s["index"],s["route"],cfg)
                if dock.stop:status,output="failed",None
                if i!=s["index"]:
                    s["failures"]=0
                s.update(index=i,status=status)
                if output is not None:
                    finish(k,json.loads(output))
                elif kind=="invalid":
                    s["feedback"]=rec.get("error","invalid JSON")
                print(k,kind,status,flush=True)
                save()
    if "elapsed" not in state or "end" not in state:
        state.update(elapsed=round(time.monotonic()-started,3),end=stamp())
    state["summary"]=summarize(state["attempts"])
    state["replay"]=bool(offline)
    if ledger is not None:
        state["budget"]=ledger.summary()
    save()
    report(folder,state)
    dock.push(jobs,state,True)
    if gateway is not None:
        gateway.close()
    return all(x["status"]=="done" for x in info.values())

def ancestors(k,jobs):
    deps=set()
    todo=list(jobs[k]["depends_on"])
    while todo:
        d=todo.pop()
        if d not in deps:
            deps.add(d)
            todo.extend(jobs[d]["depends_on"])
    return deps

if __name__=="__main__":
    setup_path()
    ap=argparse.ArgumentParser()
    ap.add_argument("--plan",type=Path,default=ROOT/"demo.json")
    ap.add_argument("--live",action="store_true")
    ap.add_argument("--resume",help="existing run name")
    ap.add_argument("--ag2",action="store_true",help="Use AG2 for assignment and outcome routing")
    args=ap.parse_args()
    run=args.resume or (("run-" if args.live else "offline-")+datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    require(re.fullmatch("[A-Za-z0-9_-]+",run),"invalid run name")
    out=ROOT/"runs"/run
    if args.resume:
        require((out/"tasks.json").is_file(),"run not found")
    else:
        out.mkdir(parents=True,exist_ok=False)
    print("LIVE" if args.live else "OFFLINE REPLAY (no model calls)",out,flush=True)
    config=load_config(ROOT)
    if args.ag2:
        config.update(engine="ag2",effort="medium")
    ok=execute(read(args.plan),config,out,None if args.live else ROOT/"runs/demo")
    print("PASS" if ok else "FAIL",out/"report.md",flush=True)
    raise SystemExit(0 if ok else 1)
