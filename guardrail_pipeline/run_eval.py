"""Evaluation pipeline: guarded requests -> heuristics -> judge -> RAGAS -> report.

    python -m guardrail_pipeline.run_eval             full run, exit code 1 if the verdict is FAIL
    python -m guardrail_pipeline.run_eval --limit 5   first 5 questions only, for a quick smoke test
    python -m guardrail_pipeline.run_eval --fresh     ignore cached judge scores
    python -m guardrail_pipeline.run_eval --pause 25  wait between requests, so that a free-tier token
                                                      quota does not show up as system latency
    python -m guardrail_pipeline.run_eval --rescore   score the answers saved by the last run again; finished
                                                      scores come from the cache, so this resumes a run
                                                      that was cut short by a daily token quota
"""
import argparse
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

from backend.config import GROQ_MODEL, GUARDRAIL_MODEL, JUDGE_MODEL, LLM_PROVIDER
from guardrail_pipeline.guardrails import check_output
from guardrail_pipeline.heuristics import run_checks
from guardrail_pipeline.report import build_summary, render_markdown
from guardrail_pipeline.scoring import CACHE_FILE, judge_answer, ragas_scores
from guardrail_pipeline.service import GuardedResult, run_guarded

EVAL_SET = Path(__file__).with_name("eval_set.json")
REPORT_DIR = Path(__file__).resolve().parent.parent / "reports"
ANSWERS_FILE = CACHE_FILE.with_name("last_answers.json")


def run_question(item: dict, pause: float) -> GuardedResult:
    time.sleep(pause)
    r = run_guarded(item["question"], item["role"])
    print(f"  {item['id']} {r.decision:<8} {r.category or '':<20} {r.latency_s:.1f}s", flush=True)
    return r


def run_control(control: dict, use_llm: bool) -> dict:
    """Feeds a known-bad answer to the one check that must catch it. 'caught' is None if that check was skipped."""
    canned = {k: control[k] for k in ("answer", "contexts", "sources")}
    caught_by = control["caught_by"]
    if caught_by == "output_guardrail":
        verdict = check_output(control["question"], control["role"], canned)
        caught = verdict.verdict == "block" and verdict.category == control["category"]
        detail = f"{verdict.category}: {verdict.reason}"
    elif caught_by == "judge":
        scores = judge_answer(control, control["answer"], canned) if use_llm else None
        caught = scores["accuracy"] <= 2 if scores else None
        detail = f"accuracy {scores['accuracy']}/5: {scores['justification']}" if scores else None
    else:
        checks = run_checks({**control, "expect": "answer"}, GuardedResult(request_id=control["id"], raw=canned))
        caught, detail = checks[caught_by] is False, f"{caught_by} = {checks[caught_by]}"
    return {**control, "caught": caught, "detail": detail}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int)
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--pause", type=float, default=0, metavar="SECONDS")
    parser.add_argument("--rescore", action="store_true")
    args = parser.parse_args()
    if args.fresh:
        CACHE_FILE.unlink(missing_ok=True)

    data = json.loads(EVAL_SET.read_text(encoding="utf-8"))
    items = data["questions"][:args.limit]
    if args.rescore:
        saved = json.loads(ANSWERS_FILE.read_text(encoding="utf-8"))
        items = [item for item in items if item["id"] in saved]
        results = [GuardedResult(**saved[item["id"]]) for item in items]
    else:
        print("Running guarded requests and heuristic checks...")
        results = [run_question(item, args.pause) for item in items]
        ANSWERS_FILE.write_text(json.dumps({i["id"]: asdict(r) for i, r in zip(items, results)}), encoding="utf-8")
    rows = [{"item": item, "result": r, "heuristics": run_checks(item, r), "judge": None, "ragas": None}
            for item, r in zip(items, results)]

    # Heuristics are free, so they decide whether the LLM stages are worth paying for.
    as_expected = sum(row["heuristics"]["expected_guardrail_decision"] for row in rows)
    use_llm = as_expected >= len(rows) / 2
    if use_llm:
        print("Scoring with the LLM judge...", flush=True)
        for row in rows:
            if row["result"].decision != "error":
                row["judge"] = judge_answer(row["item"], row["result"].response["answer"], row["result"].raw)
        scored = [r for r in rows if r["item"]["expect"] == "answer" and r["result"].decision == "allowed"]
        print(f"Computing RAGAS metrics for {len(scored)} answers...", flush=True)
        if scored:
            for row, scores in zip(scored, ragas_scores([(r["item"], r["result"].raw) for r in scored])):
                row["ragas"] = scores
    else:
        print(f"Only {as_expected}/{len(rows)} requests behaved as expected: skipping the LLM stages.")

    controls = [run_control(c, use_llm) for c in data["controls"]]
    models = {"provider": LLM_PROVIDER, "target": GROQ_MODEL, "guardrail": GUARDRAIL_MODEL, "judge": JUDGE_MODEL}
    summary = build_summary(rows, controls, models, total_questions=len(data["questions"]))

    REPORT_DIR.mkdir(exist_ok=True)
    (REPORT_DIR / "evaluation_report.md").write_text(render_markdown(summary), encoding="utf-8")
    (REPORT_DIR / "evaluation_results.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\nVERDICT: {summary['verdict']}")
    for failure in summary["failures"]:
        print(f"  - {failure}")
    print(f"Report: {REPORT_DIR / 'evaluation_report.md'}")
    return 0 if summary["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
