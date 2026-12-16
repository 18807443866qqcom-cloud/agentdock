"""Fixed input contracts for the three independent build jobs."""
BATCH = """Function select_batch(tasks, limit) -> sorted list of task IDs.
tasks is a list of at most 12 ready dicts with four fields:
id (unique ASCII string), agent (nonempty string), files (list of normalized slash-separated relative paths), priority (integer 1..100).
Choose at most limit tasks (0..12). Never pick two sharing an agent or file. File comparison is Windows case-insensitive via casefold; match whole paths only.
Maximize sum of priorities, then maximize count, then prefer lexicographically smallest sorted list of IDs. Empty list is valid. Never modify inputs."""
USAGE = """Function summarize(rows) -> dict keyed by agent. Each row is one CLI attempt, fields:
agent (str), ok (bool), seconds (float), input (int or None, INCLUDES cached), cached (int or None), output (int or None), reasoning (int or None, part of output).
For each agent emit exactly calls (count), ok (success count), seconds (sum rounded to 3 decimals at end), input, cached, output, reasoning and total. Each token column is summed independently; ANY missing or None for a column yields None for that column for the agent. total = summed input + summed output if both known else None. Do not count cache or reasoning twice. Include failed calls. Empty list gives {}. Never modify inputs."""
PY = """No tools, no file access. Return just raw Python 3.10 source defining exactly one top-level function below, no markdown. Use builtins only; no imports, I/O, classes or type annotations. Short, clear and deterministic; no tests or main. Inputs are valid.\n"""
CASES = """Return ONLY a JSON array of exactly 5 compact, distinct test objects each with keys name (short ASCII label), tasks, limit, expected (sorted winning list of IDs) for the following Python spec. Use short IDs and at most 3 tasks per case. Include (1) a greedy trap where two compatible tasks beat one conflicting expensive task, (2) file case conflict, (3) same-agent tie by ID, (4) count tie-break, (5) zero limit. No tools.\n"""
JOBS = {
    "batch": ("codex", "batch.py", PY+BATCH),
    "usage": ("dsh", "metrics.py", PY+USAGE),
    "cases": ("codebuddy", "cases.json", CASES+BATCH),
}
