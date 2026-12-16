def summarize(rows):
    result = {}
    token_columns = ("input", "cached", "output", "reasoning")
    for row in rows:
        agent = row["agent"]
        stats = result.get(agent)
        if stats is None:
            stats = {
                "calls": 0,
                "ok": 0,
                "seconds": 0.0,
                "input": 0,
                "cached": 0,
                "output": 0,
                "reasoning": 0,
            }
            result[agent] = stats
        stats["calls"] += 1
        if row["ok"]:
            stats["ok"] += 1
        stats["seconds"] += row["seconds"]
        for column in token_columns:
            value = row.get(column)
            if value is None:
                stats[column] = None
            elif stats[column] is not None:
                stats[column] += value
    for stats in result.values():
        stats["seconds"] = round(stats["seconds"], 3)
        if stats["input"] is None or stats["output"] is None:
            stats["total"] = None
        else:
            stats["total"] = stats["input"] + stats["output"]
    return result
