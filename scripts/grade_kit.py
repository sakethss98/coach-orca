"""Hand grading kit (Fix pass 1): the same messages through two model configurations, replies side by side.

Set: data/evals/grade_set.jsonl (gitignored; real messages with the conversation before them, and eval cases).
Configurations: config/models.yaml `grading_configs` (A = as configured, B = the agent on another model).
Output: data/evals/grading_<date>.md (X / Y in a random order per message, empty Grade and Note columns, tokens and
cost per reply, averages per configuration) and data/evals/grading_<date>_key.json (which is which).

PRIVACY. Everything here holds their own messages, so it stays in data/ (gitignored), never docs/.

Usage:
  python scripts/grade_kit.py                          # every item on every configuration (~10 min, ~$1)
  python scripts/grade_kit.py --only real-01,G-1       # some items
  python scripts/grade_kit.py --score data/evals/grading_<date>.md   # average grade per configuration
"""
import argparse
import json
import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["LANGCHAIN_TRACING_V2"] = "false"     # their messages never go to a trace from here
os.environ["LANGSMITH_TRACING"] = "false"

from core.config import ROOT  # noqa: E402
from evals import grading  # noqa: E402

SET = ROOT / "data" / "evals" / "grade_set.jsonl"


def _init_worker() -> None:
    import atexit
    from core import mcp_tools
    atexit.register(mcp_tools.close)


def _play(item: dict, config: str) -> dict:
    return grading.play(item, config)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--only", help="comma-separated item ids")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--seed", type=int, help="the X/Y order (default: today's date)")
    p.add_argument("--score", type=Path, help="a filled-in sheet: print the average grade per configuration")
    args = p.parse_args()
    if args.score:
        key = json.loads(args.score.with_name(args.score.stem + "_key.json").read_text())
        for config, grades in sorted(grading.scores(args.score.read_text(), key).items()):
            print(f"{config}: {sum(grades) / len(grades):.2f} average over {len(grades)} graded replies")
        return
    items = [json.loads(line) for line in SET.read_text().splitlines() if line.strip()]
    if args.only:
        wanted = set(args.only.split(","))
        items = [i for i in items if i["id"] in wanted]
    names = list(grading.configs())
    tasks = [(item, config) for item in items for config in names]
    print(f"{len(items)} messages × {len(names)} configurations ({', '.join(names)}) = {len(tasks)} replies")
    results = []
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=context, initializer=_init_worker) as pool:
        futures = [pool.submit(_play, item, config) for item, config in tasks]
        for future in as_completed(futures):
            r = future.result()
            results.append(r)
            print(f"  {r['id']:<10} {r['config']}  {r['latency_s']:>5.1f} s  ${r['cost']:.4f}"
                  + (f"  FAILED {r['error']}" if r["error"] else ""))
    seed = args.seed or int(date.today().strftime("%Y%m%d"))
    text, key = grading.sheet(items, results, seed)
    out = ROOT / "data" / "evals" / f"grading_{date.today().isoformat()}.md"
    grading.save(out, text)
    grading.save_json(out.with_name(out.stem + "_key.json"), key)
    grading.save_json(out.with_name(out.stem + "_results.json"), results)
    print(f"\nSheet: {out}\nKey (don't open before grading): {out.with_name(out.stem + '_key.json')}")
    for config in names:
        rs = [r for r in results if r["config"] == config]
        print(f"{config}: ${sum(r['cost'] for r in rs) / len(rs):.4f} and "
              f"{sum(r['input_tokens'] for r in rs) / len(rs):.0f}+{sum(r['output_tokens'] for r in rs) / len(rs):.0f}"
              f" tokens a message, {sum(r['latency_s'] for r in rs) / len(rs):.1f} s")


if __name__ == "__main__":
    main()
