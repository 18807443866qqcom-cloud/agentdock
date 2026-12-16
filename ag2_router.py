"""Stateless AG2 routing. Python owns concurrency, retries counters and acceptance."""
from ag2.network import (WorkflowAdapter, WorkflowState, TransitionGraph, Envelope,
                         Transition, AgentTarget, TerminateTarget, ContextEquals, EV_TEXT)

def advance(sender, participants, context, transitions, default):
    graph=TransitionGraph(sender,transitions,default)
    state=WorkflowState(participant_order=sorted(set([sender,*participants])),
                        expected_next_speaker=sender,graph_data=graph.to_dict(),context_vars=context)
    event=Envelope("job",sender,None,EV_TEXT,{"text":"route"})
    step=WorkflowAdapter().fold(event,state)
    return step.expected_next_speaker,step.pending_close_reason

def dispatch(role,index,cfg):
    choices={k:r[index] for k,r in cfg["routes"].items() if index<len(r) and r!=["local"]}
    rules=[Transition(ContextEquals("role",k),AgentTarget(a)) for k,a in choices.items()]
    agent,reason=advance("scheduler",choices.values(),{"role":role},rules,TerminateTarget("unknown"))
    if not agent:
        raise ValueError(reason)
    return agent

def decide(kind,agent,failures,index,route,cfg):
    if kind=="pass":
        return "done",index
    if kind in ("budget","blocked"):
        return "blocked",index
    if agent=="local":
        return "failed",index
    rt=cfg.get("runtime") if isinstance(cfg.get("runtime"),dict) else {}
    retries=cfg.get("max_agent_retries", rt.get("max_agent_retries", cfg.get("max_retries",2)))
    rules=[]
    if failures<=retries and not (agent=="codex" and index):
        rules.extend(Transition(ContextEquals("result",k),AgentTarget(agent)) for k in ("invalid","timeout"))
    default=AgentTarget(route[index+1]) if index+1<len(route) else TerminateTarget("failed")
    target,reason=advance(agent,route,{"result":kind},rules,default)
    return ("pending",route.index(target)) if target else (reason,index)
