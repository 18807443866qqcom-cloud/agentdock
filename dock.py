"""AgentDock bridge. Commands are data only, scoped to one run nonce."""
import os,time,uuid,threading,subprocess
from pathlib import Path
from events import read,write_json
from policy import route_for, codex_policy, MODES

ROOT=Path(__file__).resolve().parent
procs={}
lock=threading.Lock()
def track(folder,p):
    with lock: procs[folder]=(p,time.monotonic())
def release(folder):
    with lock: procs.pop(folder,None)

class Dock:
    def __init__(self,folder,plan,offline,ledger=None,runtime=None):
        self.folder=folder
        self.enabled=folder.parent==ROOT/'runs'
        self.offline=bool(offline)
        self.ledger=ledger
        rt = runtime if isinstance(runtime,dict) else {}
        self.title=plan.get("name",folder.name)
        self.key=uuid.uuid4().hex
        self.paused=self.stop=False
        self.mode=rt.get("mode","save")
        if self.mode not in MODES: self.mode="save"
        self.assign={}
        self.log=[]
        self.last={}
        self.livefile=folder/"dock.json"
        self.controls=folder/("cmd-"+self.key)
        if self.enabled:
            self.controls.mkdir(parents=True,exist_ok=True)
            self.commands()
    def commands(self):
        if not self.enabled:return
        if not self.offline:
            try:
                m=(ROOT/'dock-mode.txt').read_text(encoding='utf-8-sig').strip()
                if m in MODES:self.mode=m
            except OSError:pass
        for f in sorted(self.controls.glob('*.cmd')):
            try:
                words=f.read_text(encoding='utf-8-sig').strip().split()
                f.unlink()
            except OSError:continue
            if words==['stop']:self.stop=True
            elif words==['pause']:self.paused=True
            elif words==['resume']:self.paused=False
            elif not self.offline and len(words)==3 and words[0]=='assign' and words[2] in ('codex','dsh','codebuddy'):
                self.assign[words[1]]=words[2]
        if self.stop:
            with lock:
                owned=[p for d,(p,_) in procs.items() if d.parent.parent==self.folder and p.poll() is None]
            for p in owned:
                if os.name=='nt':
                    subprocess.run(['taskkill','/PID',str(p.pid),'/T','/F'],encoding='utf8',errors='replace',capture_output=True,timeout=8)
                elif p.poll() is None:p.terminate()
    def route(self,k,s,role,cfg):
        """Resolve candidates for task k. Hard Codex guard applies even to frozen routes."""
        if s.get('tries') and 'route' in s:
            r=list(s['route'])
            allow,_=codex_policy(cfg)
            if not allow:r=[a for a in r if a!='codex']
            return r
        override=None if self.offline else self.assign.get(k)
        return route_for(role,cfg,mode=self.mode,override=override)
    def push(self,jobs,state,final=False):
        if not self.enabled:return
        cards={}
        waiting=[]
        done=0
        for k,s in state['jobs'].items():
            status=s['status']
            if status=='done':done+=1
            job=jobs.get(k,{})
            if status=='pending' and job.get('check') not in ('integration','zip') and not s['tries']:waiting.append(k)
            if status=='running':
                path=self.folder/'logs'/(k+'-'+str(s["tries"]))
                with lock:
                    p,t=procs.get(path,(None,0))
                pid=p.pid if p and p.poll() is None else 0
                cards[s.get('agent','dsh')]=dict(job=k,detail=job.get('title') or (job.get('prompt') or '')[:32],
                                       pid=pid,seconds=int(time.monotonic()-t) if pid else 0)
            if self.last.get(k)!=status and status!='pending':
                self.log.append(time.strftime('%H:%M:%S')+'   '+k+'  ·  '+s.get('agent','Python')+'  '+status)
            self.last[k]=status
        payload=dict(title=self.title,nonce=self.key,owner=os.getpid(),updated=time.time(),final=final,
            stopped=self.stop,paused=self.paused,offline=self.offline,mode=self.mode,done=done,total=len(jobs),
            cards=cards,waiting=waiting,log=self.log[-8:],rows=state['attempts'],disabled=state['disabled'],
            stage=state.get('stage',''),budget=(self.ledger.summary() if self.ledger else state.get('budget')))
        try:write_json(self.livefile,payload)
        except OSError:pass
