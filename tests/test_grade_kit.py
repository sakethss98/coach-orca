"""evals/grading.py (Fix pass 1 hand-grading kit): configurations, the X/Y sheet and its key, reading grades back."""
from core import models
from evals import grading

ITEMS = [{"id": "real-01", "message": "had a paneer slider", "at": "19:02", "source": "voice", "history": []},
         {"id": "G-1", "case": {"turns": [{"text": "dinner ideas", "at": "18:00"},
                                          {"text": "make it higher protein", "at": "18:02"}]}}]


def result(item_id, config, reply):
    return {"id": item_id, "config": config, "reply": reply, "error": None, "latency_s": 2.0, "input_tokens": 100,
            "output_tokens": 10, "cached_input_tokens": 50, "cost": 0.001, "models": []}


RESULTS = [result("real-01", "A", "reply A1"), result("real-01", "B", "reply B1"),
           result("G-1", "A", "reply A2|with a pipe\nand a line"), result("G-1", "B", "reply B2")]


def test_config_b_moves_only_the_jobs_it_names(monkeypatch):
    monkeypatch.setattr(models, "JOB_OVERRIDES", {})
    monkeypatch.setattr(models, "PARAM_OVERRIDES", {})
    grading.use_config("B")
    spec = grading.configs()["B"]["agent"]
    assert models.model_name("agent") == spec["model"]
    assert models.params("agent")["reasoning_effort"] == spec["reasoning_effort"]
    assert models.model_name("classifier") == models.job_config("classifier")["model"]
    grading.use_config("A")                     # back to the config file
    assert models.model_name("agent") == models.job_config("agent")["model"]
    assert models.params("agent")["reasoning_effort"] == models.job_config("agent")["params"]["reasoning_effort"]


def test_the_sheet_hides_which_is_which_and_the_key_says():
    text, key = grading.sheet(ITEMS, RESULTS, seed=7)
    assert set(key) == {"real-01", "G-1"} and all(set(v.values()) == {"A", "B"} for v in key.values())
    assert "reply A2\\|with a pipe<br>and a line" in text           # one table row per reply
    assert "## real-01 — 19:02 (voice)" in text and "> you: dinner ideas" in text
    for item_id, labels in key.items():                              # each reply sits on its label's row
        section = text.split(f"## {item_id} ")[1].split("\n## ")[0]
        for label, config in labels.items():
            row = next(line for line in section.splitlines() if line.startswith(f"| {label} |"))
            assert f"reply {config}" in row


def test_grades_are_read_back_per_configuration():
    text, key = grading.sheet(ITEMS, RESULTS, seed=7)
    filled = []
    for line in text.splitlines():
        if line.startswith("| X |"):
            line = line.replace("|  |  |", "| 5 | good |", 1)
        elif line.startswith("| Y |"):
            line = line.replace("|  |  |", "| 2 |  |", 1)
        filled.append(line)
    got = grading.scores("\n".join(filled), key)
    expected = {"A": [], "B": []}
    for item_id, labels in key.items():
        expected[labels["X"]].append(5)
        expected[labels["Y"]].append(2)
    assert {k: sorted(v) for k, v in got.items()} == {k: sorted(v) for k, v in expected.items()}


def test_ungraded_rows_are_not_counted():
    text, key = grading.sheet(ITEMS, RESULTS, seed=7)
    assert grading.scores(text, key) == {}
