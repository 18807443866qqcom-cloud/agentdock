"""Offline routing check. These names are labels only, no CLI is run."""
from ag2.network import Envelope, TransitionGraph, WorkflowState

def main():
    labels = ["codex", "dsh", "codebuddy"]
    graph = TransitionGraph.loads(TransitionGraph.sequence(labels).dumps())
    state = WorkflowState(participant_order=labels, expected_next_speaker=graph.initial_speaker)
    path = []
    for turn in range(graph.max_turns):
        sender = state.expected_next_speaker
        path.append(sender)
        event = Envelope("offline", sender, None, "text", {"text":"done"})
        target = next((t.then for t in graph.transitions if t.when.evaluate(state, event)), graph.default_target)
        decision = target.resolve(state, event)
        state.expected_next_speaker = decision.next_speaker
        if decision.next_speaker is None:
            break
    assert path == labels and decision.close_reason == "sequence_complete"
    print("AG2 offline routing PASS:", " -> ".join(path), decision.close_reason)

if __name__ == "__main__":
    main()
