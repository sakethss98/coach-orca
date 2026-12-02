"""config/models.yaml: which model does which job, the OPENAI_MODEL override, cost, and what runs records."""
import json

import pytest

from langchain_core.messages import AIMessage
from pydantic import BaseModel

from core import db, llm, models


def test_each_job_has_its_model(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    assert models.model_name("agent") == "gpt-6.1-terra"
    assert {models.model_name(j) for j in ("structured", "classifier")} == {"gpt-6.1-terra"}
    assert {models.model_name(j) for j in ("citation_check", "parse")} == {"gpt-6-luna"}
    assert models.model_name("judge") == "gpt-6.2-sol"
    assert models.model_name("embeddings") == "text-embedding-3-small"
    assert models.job_config("template_draft")["model"]          # declared, unused


def test_no_model_ids_in_code():
    """Model ids live only in config/models.yaml (Fix pass 1): code names jobs."""
    import re
    from core.config import ROOT
    ids = re.compile(r"[\"']gpt-(5|6)[\w.-]*[\"']")
    for folder in ("core", "modules", "connectors", "channels", "evals", "scripts", "mcp_servers"):
        for path in (ROOT / folder).rglob("*.py"):
            assert not ids.search(path.read_text()), path


def test_job_overrides_win_over_the_config(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.setitem(models.JOB_OVERRIDES, "agent", "gpt-6.2-sol")
    assert models.model_name("agent") == "gpt-6.2-sol" and models.model_name("structured") == "gpt-6.1-terra"


def test_openai_model_env_overrides_only_the_jobs_it_used_to(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "gpt-6-luna")
    jobs = ("classifier", "citation_check", "parse", "agent", "structured")
    assert {j: models.model_name(j) for j in jobs} == dict.fromkeys(jobs, "gpt-6-luna")
    assert models.model_name("judge") == "gpt-6.2-sol"
    assert models.model_name("embeddings") == "text-embedding-3-small"
    assert models.model_name("agent", override="gpt-6.2-sol") == "gpt-6.2-sol"   # a skill's model wins


def test_params_reach_the_model(monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    classifier = models.chat("classifier")
    assert (classifier.model_name, classifier.reasoning) == ("gpt-6.1-terra", {"effort": "low"})
    agent = models.chat("agent")
    assert (agent.model_name, agent.reasoning) == ("gpt-6.1-terra", {"effort": "medium"})
    for job in ("classifier", "agent", "judge"):      # every chat job: Responses API, nothing stored at OpenAI
        m = models.chat(job)
        assert m.use_responses_api is True and m.store is False
        assert m.temperature is None and m.top_p is None and m.reasoning_effort is None


def test_params_overrides_still_set_the_effort(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setitem(models.PARAM_OVERRIDES, "agent", {"reasoning_effort": "low"})
    assert models.chat("agent").reasoning == {"effort": "low"}


def test_cost_from_the_price_table():
    assert models.cost("gpt-6.1-terra", 1_000_000, 100_000) == 1.00 + 0.5
    assert models.cost("gpt-6.1-terra", None, None) is None and models.cost("some-other-model", 10, 10) is None


def test_cached_and_cache_write_tokens_have_their_own_price():
    # 1M input of which 600k cached and 100k written: 300k fresh × $1 + 600k × $0.05 + 100k × $1.25, + 0 out
    assert models.cost("gpt-6.1-terra", 1_000_000, 0, cached_input_tokens=600_000,
                       cache_write_tokens=100_000) == pytest.approx(0.30 + 0.03 + 0.125)
    # a model without a cached price (old rows) prices them as input
    assert models.cost("text-embedding-3-small", 1_000_000, 0, cached_input_tokens=500_000) == pytest.approx(0.02)


def test_usage_row_reads_the_cache_details():
    message = AIMessage(content="", usage_metadata={
        "input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
        "input_token_details": {"cache_read": 64, "cache_creation": 0}})
    assert models.usage_row(message) == {"input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 64,
                                         "cache_write_tokens": 0}
    assert models.usage_row(None)["input_tokens"] is None


class Answer(BaseModel):
    ok: bool


class FakeStructured:
    """What with_structured_output(include_raw=True) gives back, with token usage on the raw message."""
    def __init__(self, model):
        self.model = model

    def with_structured_output(self, schema, include_raw=False):
        return self

    def invoke(self, messages):
        raw = AIMessage(content="", usage_metadata={"input_tokens": 120, "output_tokens": 8, "total_tokens": 128,
                                                    "input_token_details": {"cache_read": 100}})
        return {"raw": raw, "parsed": Answer(ok=True), "parsing_error": None}


def test_every_run_records_job_model_tokens_and_latency(temp_db, monkeypatch):
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.setattr(models, "chat", lambda job, override=None: FakeStructured(models.model_name(job)))
    assert llm.structured_call("food", Answer, "system", "user", 1, job="parse").ok
    llm.structured_call("judge", Answer, "system", "user", job="judge")
    food, judge = reversed(db.recent_runs(2))
    assert (food["kind"], food["job"], food["model"], food["input_tokens"], food["output_tokens"],
            food["cached_input_tokens"]) == ("food", "parse", "gpt-6-luna", 120, 8, 100)
    assert (judge["job"], judge["model"]) == ("judge", "gpt-6.2-sol")
    assert food["latency_ms"] is not None and json.loads(food["output_json"]) == {"ok": True}


def test_a_database_without_the_cache_columns_still_logs_runs(temp_db):
    """Live tests and scripts can write to a database init_db hasn't migrated yet: the run is logged without them."""
    with db.connect() as conn:
        conn.execute("ALTER TABLE runs DROP COLUMN cached_input_tokens")
    db.log_run("check", "gpt-6-luna", [], {}, job="classifier", input_tokens=10, output_tokens=1,
               cached_input_tokens=5, cache_write_tokens=0)
    assert db.recent_runs(1)[0]["input_tokens"] == 10
