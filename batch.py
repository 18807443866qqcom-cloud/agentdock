def select_batch(tasks, limit):
    ordered = sorted(
        (t["id"], t["agent"], {p.casefold() for p in t["files"]}, t["priority"])
        for t in tasks
    )
    best = (0, 0, [])
    for mask in range(1 << len(ordered)):
        if mask.bit_count() > limit:
            continue
        agents = set()
        files = set()
        ids = []
        score = 0
        for i, (task_id, agent, paths, priority) in enumerate(ordered):
            if not mask & (1 << i):
                continue
            if agent in agents or not files.isdisjoint(paths):
                break
            agents.add(agent)
            files.update(paths)
            ids.append(task_id)
            score += priority
        else:
            best = min(best, (-score, -len(ids), ids))
    return best[2]
