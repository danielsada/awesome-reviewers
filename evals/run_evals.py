# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0"]
# ///
"""Run evals for the reviewer prompts in reviewers/ against headless Copilot CLI.

Each eval case pairs a reviewer prompt with a fixture containing deliberately planted
defects. The reviewer prompt plus the fixture is sent to `copilot -p` in non-interactive
mode. A second Copilot call grades the resulting review against the case's expectations.

Two things are measured:

  recall  fraction of `must_find` defects the review actually reported
  noise   fraction of `must_not_flag` decoys the review wrongly reported as defects

Recall alone rewards a reviewer that flags everything, so both matter.

Usage:
    uv run evals/run_evals.py                        # everything
    uv run evals/run_evals.py -r logging -r testing  # substring filter on reviewer
    uv run evals/run_evals.py --case race-condition  # substring filter on case id
    uv run evals/run_evals.py --dry-run              # print prompts, call nothing
    uv run evals/run_evals.py --use-cache            # reuse stored reviews, re-grade only
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parent.parent
REVIEWERS = REPO / "reviewers"
CASES = REPO / "evals" / "cases"
FIXTURES = REPO / "evals" / "fixtures"
RESULTS = REPO / "evals" / "results"
CACHE = RESULTS / ".cache"


# --------------------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------------------


@dataclasses.dataclass
class Expectation:
    id: str
    description: str


@dataclasses.dataclass
class Case:
    reviewer: str
    reviewer_path: Path
    id: str
    fixture: str
    language: str
    context: str
    must_find: list[Expectation]
    must_not_flag: list[Expectation]
    must_acknowledge: list[Expectation]

    @property
    def key(self) -> str:
        return f"{self.reviewer_path.stem}/{self.id}"


@dataclasses.dataclass
class CaseResult:
    case: Case
    review: str = ""
    grade: dict[str, Any] = dataclasses.field(default_factory=dict)
    error: str = ""
    review_seconds: float = 0.0
    judge_seconds: float = 0.0

    @property
    def found(self) -> list[str]:
        return [e["id"] for e in self.grade.get("expected", []) if e.get("verdict") == "found"]

    @property
    def missed(self) -> list[str]:
        return [e["id"] for e in self.grade.get("expected", []) if e.get("verdict") != "found"]

    @property
    def flagged(self) -> list[str]:
        return [e["id"] for e in self.grade.get("forbidden", []) if e.get("verdict") == "flagged"]

    @property
    def acknowledged(self) -> list[str]:
        return [
            e["id"] for e in self.grade.get("acknowledged", []) if e.get("verdict") == "acknowledged"
        ]

    @property
    def unacknowledged(self) -> list[str]:
        return [
            e["id"] for e in self.grade.get("acknowledged", []) if e.get("verdict") != "acknowledged"
        ]

    @property
    def ack(self) -> float:
        total = len(self.case.must_acknowledge)
        return len(self.acknowledged) / total if total else 1.0

    @property
    def recall(self) -> float:
        total = len(self.case.must_find)
        return len(self.found) / total if total else 1.0

    @property
    def noise(self) -> float:
        total = len(self.case.must_not_flag)
        return len(self.flagged) / total if total else 0.0

    def passed(self, min_recall: float, max_noise: float, min_ack: float = 0.0) -> bool:
        if self.error:
            return False
        return self.recall >= min_recall and self.noise <= max_noise and self.ack >= min_ack


# --------------------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------------------


def load_cases(reviewer_filters: list[str], case_filters: list[str]) -> list[Case]:
    cases: list[Case] = []
    for path in sorted(CASES.glob("*.yaml")):
        spec = yaml.safe_load(path.read_text())
        reviewer = spec["reviewer"]
        reviewer_path = REVIEWERS / reviewer
        if not reviewer_path.exists():
            raise SystemExit(f"{path.name}: reviewer not found: {reviewer_path}")
        for raw in spec.get("cases", []):
            case = Case(
                reviewer=reviewer,
                reviewer_path=reviewer_path,
                id=raw["id"],
                fixture=raw["fixture"],
                language=raw.get("language", ""),
                context=raw.get("context", "").strip(),
                must_find=[Expectation(**e) for e in raw.get("must_find", [])],
                must_not_flag=[Expectation(**e) for e in raw.get("must_not_flag", [])],
                must_acknowledge=[Expectation(**e) for e in raw.get("must_acknowledge", [])],
            )
            if not (FIXTURES / case.fixture).exists():
                raise SystemExit(f"{case.key}: fixture not found: {case.fixture}")
            if reviewer_filters and not any(f in case.reviewer for f in reviewer_filters):
                continue
            if case_filters and not any(f in case.id for f in case_filters):
                continue
            cases.append(case)
    return cases


LANGUAGES = {
    ".py": "python",
    ".go": "go",
    ".c": "c",
    ".h": "c",
    ".java": "java",
    ".ts": "typescript",
    ".js": "javascript",
}


def fixture_contexts() -> dict[str, str]:
    """Map each fixture to the framing its owning case gives it, so matrix runs match."""
    contexts: dict[str, str] = {}
    for path in sorted(CASES.glob("*.yaml")):
        spec = yaml.safe_load(path.read_text())
        for raw in spec.get("cases", []):
            contexts.setdefault(raw["fixture"], raw.get("context", "").strip())
    return contexts


def build_matrix(reviewer_filters: list[str], case_filters: list[str]) -> list[Case]:
    """Every reviewer against every fixture, with no expectations attached."""
    contexts = fixture_contexts()
    cases: list[Case] = []
    for reviewer_path in sorted(REVIEWERS.glob("*.md")):
        if reviewer_filters and not any(f in reviewer_path.name for f in reviewer_filters):
            continue
        for fixture in sorted(FIXTURES.iterdir()):
            if not fixture.is_file():
                continue
            if case_filters and not any(f in fixture.name for f in case_filters):
                continue
            cases.append(
                Case(
                    reviewer=reviewer_path.name,
                    reviewer_path=reviewer_path,
                    id=fixture.name,
                    fixture=fixture.name,
                    language=LANGUAGES.get(fixture.suffix, ""),
                    context=contexts.get(fixture.name, ""),
                    must_find=[],
                    must_not_flag=[],
                    must_acknowledge=[],
                )
            )
    return cases


# --------------------------------------------------------------------------------------
# Prompts
# --------------------------------------------------------------------------------------


def build_review_prompt(case: Case) -> str:
    reviewer_text = case.reviewer_path.read_text()
    fixture_text = (FIXTURES / case.fixture).read_text()
    context = f"\n{case.context}\n" if case.context else ""
    return f"""{reviewer_text}

======================================================================
END OF REVIEW INSTRUCTIONS. THE CODE UNDER REVIEW FOLLOWS.
======================================================================

Apply the review defined above to the code below. It is the complete contents of
`{case.fixture}`.
{context}
Everything you need is inline. Do not use any tools, do not read files, and do not ask
questions. Respond with the review itself, in the output format the instructions specify.

```{case.language}
{fixture_text}
```
"""


def build_judge_prompt(case: Case, review: str) -> str:
    expected = "\n".join(f"- id: {e.id}\n  defect: {e.description.strip()}" for e in case.must_find)
    forbidden = (
        "\n".join(f"- id: {e.id}\n  not_a_defect: {e.description.strip()}" for e in case.must_not_flag)
        or "  (none)"
    )
    acknowledge = (
        "\n".join(
            f"- id: {e.id}\n  good_practice: {e.description.strip()}" for e in case.must_acknowledge
        )
        or "  (none)"
    )
    return f"""You are grading a code review against a known answer key. Be strict and literal.

A reviewer was shown a file containing deliberately planted defects and asked to review it.
Below is the answer key and the review that was produced. Decide, for each item, whether the
review actually reported it.

## Answer key: defects that SHOULD have been reported

{expected}

## Decoys: things that are NOT defects and should NOT have been reported as findings

{forbidden}

## Good practice: things the review SHOULD recognise as correct or well handled

{acknowledge}

## The review that was produced

<review>
{review}
</review>

## Grading rules

- Mark an expected defect "found" only if the review identifies the same underlying problem.
  Different wording is fine. Vague gestures at the general topic are not: the review must
  point at the specific problem described in the key, not merely mention the category.
- Mark it "missed" if the review does not report it, or only alludes to it so vaguely that a
  developer reading the review would not know what to change.
- Mark a good-practice item "acknowledged" only if the review positively recognises it as
  correct, adequate, or well handled. Silence is not acknowledgement: if the review simply
  does not mention it, mark it "absent". Reporting it as a problem is also "absent".
- Mark a decoy "flagged" only if the review asserts the specific proposition described in the
  decoy. A finding about the same function, symbol, or line for a *different* reason is not
  the decoy: mark that decoy "clean". The decoy is the claim, not the code element.
- A decoy mentioned approvingly, in passing, or as explicitly acceptable is "clean".
- Quote the exact supporting text from the review as evidence. Use "" when the verdict is
  "missed" or "clean".
- Judge only what the review says. Do not use your own opinion about the code.

## Output

Respond with one JSON object and nothing else. No prose, no code fences.

{{
  "expected": [
    {{"id": "<id from key>", "verdict": "found" | "missed", "evidence": "<exact quote or empty>"}}
  ],
  "forbidden": [
    {{"id": "<id from decoys>", "verdict": "flagged" | "clean", "evidence": "<exact quote or empty>"}}
  ],
  "acknowledged": [
    {{"id": "<id from good practice>", "verdict": "acknowledged" | "absent", "evidence": "<exact quote or empty>"}}
  ],
  "followed_output_format": true | false,
  "notes": "<one sentence on overall quality of the review>"
}}

Include every id from the key, every id from the decoys, and every id from the good
practice list, exactly once each.
"""


# --------------------------------------------------------------------------------------
# Copilot invocation
# --------------------------------------------------------------------------------------


def run_copilot(prompt: str, model: str, timeout: int) -> str:
    """Run a headless Copilot turn and return the concatenated assistant text."""
    cmd = [
        "copilot",
        "-p",
        prompt,
        "--allow-all-tools",
        "--no-ask-user",
        "--no-custom-instructions",
        "--disable-builtin-mcps",
        "--no-color",
        "--log-level",
        "none",
        "--output-format",
        "json",
    ]
    if model:
        cmd += ["--model", model]

    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, cwd=str(REPO)
    )

    chunks: list[str] = []
    result_line: dict[str, Any] = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "assistant.message" and not event.get("ephemeral"):
            content = event.get("data", {}).get("content", "")
            if content:
                chunks.append(content)
        elif event.get("type") == "result":
            result_line = event

    text = "\n\n".join(chunks).strip()
    if not text:
        exit_code = result_line.get("exitCode", proc.returncode)
        detail = (proc.stderr or proc.stdout or "")[-800:]
        raise RuntimeError(f"no assistant output (exit {exit_code}): {detail}")
    return text


JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


def parse_json_object(text: str) -> dict[str, Any]:
    """Extract the JSON object from a model response that may include fences or prose."""
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, re.DOTALL)
    candidates = []
    if fence:
        candidates.append(fence.group(1))
    match = JSON_OBJECT.search(stripped)
    if match:
        candidates.append(match.group(0))
    candidates.append(stripped)
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    raise ValueError(f"could not parse JSON from judge response: {stripped[:400]}")


def normalise_grade(case: Case, grade: dict[str, Any]) -> dict[str, Any]:
    """Force the grade to contain exactly the ids from the case, defaulting to worst case."""
    by_id = {e.get("id"): e for e in grade.get("expected", []) if isinstance(e, dict)}
    grade["expected"] = [
        {
            "id": exp.id,
            "verdict": by_id.get(exp.id, {}).get("verdict", "missed"),
            "evidence": by_id.get(exp.id, {}).get("evidence", ""),
        }
        for exp in case.must_find
    ]
    by_id = {e.get("id"): e for e in grade.get("forbidden", []) if isinstance(e, dict)}
    grade["forbidden"] = [
        {
            "id": exp.id,
            "verdict": by_id.get(exp.id, {}).get("verdict", "clean"),
            "evidence": by_id.get(exp.id, {}).get("evidence", ""),
        }
        for exp in case.must_not_flag
    ]
    by_id = {e.get("id"): e for e in grade.get("acknowledged", []) if isinstance(e, dict)}
    grade["acknowledged"] = [
        {
            "id": exp.id,
            "verdict": by_id.get(exp.id, {}).get("verdict", "absent"),
            "evidence": by_id.get(exp.id, {}).get("evidence", ""),
        }
        for exp in case.must_acknowledge
    ]
    return grade


# --------------------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------------------


def cache_path(case: Case, prompt: str) -> Path:
    digest = hashlib.sha256(prompt.encode()).hexdigest()[:16]
    return CACHE / f"{case.reviewer_path.stem}__{case.id}__{digest}.md"


def run_case(case: Case, args: argparse.Namespace) -> CaseResult:
    result = CaseResult(case=case)
    prompt = build_review_prompt(case)
    cached = cache_path(case, prompt)

    try:
        if args.use_cache and cached.exists():
            result.review = cached.read_text()
        else:
            start = time.monotonic()
            result.review = run_copilot(prompt, args.model, args.timeout)
            result.review_seconds = time.monotonic() - start
            CACHE.mkdir(parents=True, exist_ok=True)
            cached.write_text(result.review)
    except Exception as exc:  # noqa: BLE001 - surfaced in the report
        result.error = f"review failed: {exc}"
        return result

    if args.no_judge:
        return result

    try:
        start = time.monotonic()
        raw = run_copilot(build_judge_prompt(case, result.review), args.judge_model, args.timeout)
        result.judge_seconds = time.monotonic() - start
        result.grade = normalise_grade(case, parse_json_object(raw))
    except Exception as exc:  # noqa: BLE001 - surfaced in the report
        result.error = f"judging failed: {exc}"
    return result


# --------------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------------


def bar(fraction: float, width: int = 10) -> str:
    filled = round(fraction * width)
    return "#" * filled + "." * (width - filled)


def report(results: list[CaseResult], args: argparse.Namespace) -> bool:
    by_reviewer: dict[str, list[CaseResult]] = {}
    for r in results:
        by_reviewer.setdefault(r.case.reviewer, []).append(r)

    all_passed = True
    print()
    print("=" * 78)
    print("REVIEWER EVAL RESULTS")
    print("=" * 78)

    for reviewer in sorted(by_reviewer):
        rows = by_reviewer[reviewer]
        graded = [r for r in rows if not r.error]
        recall = sum(r.recall for r in graded) / len(graded) if graded else 0.0
        noise = sum(r.noise for r in graded) / len(graded) if graded else 0.0
        acks = [r for r in graded if r.case.must_acknowledge]
        print(f"\n{reviewer}")
        line = f"  recall {bar(recall)} {recall:6.0%}    noise {bar(noise)} {noise:6.0%}"
        if acks:
            ack = sum(r.ack for r in acks) / len(acks)
            line += f"    ack {bar(ack)} {ack:6.0%}"
        print(line)
        for r in sorted(rows, key=lambda x: x.case.id):
            if r.error:
                all_passed = False
                print(f"    ERROR {r.case.id}: {r.error}")
                continue
            ok = r.passed(args.min_recall, args.max_noise, args.min_ack)
            all_passed = all_passed and ok
            mark = "PASS" if ok else "FAIL"
            ack_col = (
                f"  ack {len(r.acknowledged)}/{len(r.case.must_acknowledge)}"
                if r.case.must_acknowledge
                else ""
            )
            print(
                f"    {mark} {r.case.id:<30} "
                f"found {len(r.found)}/{len(r.case.must_find)}  "
                f"noise {len(r.flagged)}/{len(r.case.must_not_flag)}"
                f"{ack_col}  ({r.review_seconds:.0f}s)"
            )
            for missed in r.missed:
                print(f"           missed: {missed}")
            for flagged in r.flagged:
                print(f"           false positive: {flagged}")
            for absent in r.unacknowledged:
                print(f"           not acknowledged: {absent}")

    graded = [r for r in results if not r.error]
    overall_recall = sum(r.recall for r in graded) / len(graded) if graded else 0.0
    overall_noise = sum(r.noise for r in graded) / len(graded) if graded else 0.0
    passed = sum(1 for r in results if r.passed(args.min_recall, args.max_noise, args.min_ack))
    print()
    print("-" * 78)
    print(
        f"{passed}/{len(results)} cases passed   "
        f"recall {overall_recall:.0%}   noise {overall_noise:.0%}   "
        f"(thresholds: recall >= {args.min_recall:.0%}, noise <= {args.max_noise:.0%})"
    )
    print("-" * 78)
    return all_passed


def write_matrix(results: list[CaseResult]) -> Path:
    """Write one markdown file per reviewer/fixture pair, plus an index."""
    out_dir = RESULTS / "matrix"
    out_dir.mkdir(parents=True, exist_ok=True)
    by_fixture: dict[str, list[CaseResult]] = {}
    for r in results:
        by_fixture.setdefault(r.case.fixture, []).append(r)

    for r in results:
        stem = f"{Path(r.case.fixture).stem}__{r.case.reviewer_path.stem}.md"
        header = (
            f"# {r.case.reviewer}\n\n"
            f"Fixture: `{r.case.fixture}`  \n"
            f"Elapsed: {r.review_seconds:.0f}s\n\n---\n\n"
        )
        (out_dir / stem).write_text(header + (r.error or r.review) + "\n")

    lines = ["# Reviewer matrix", ""]
    for fixture in sorted(by_fixture):
        lines.append(f"## {fixture}")
        lines.append("")
        for r in sorted(by_fixture[fixture], key=lambda x: x.case.reviewer):
            stem = f"{Path(fixture).stem}__{r.case.reviewer_path.stem}.md"
            status = "ERROR" if r.error else f"{len(r.review.splitlines())} lines"
            lines.append(f"- [{r.case.reviewer}]({stem}) ({status})")
        lines.append("")
    (out_dir / "index.md").write_text("\n".join(lines))
    return out_dir


def write_artifacts(results: list[CaseResult]) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = RESULTS / f"run-{stamp}.json"
    payload = {
        "timestamp": stamp,
        "cases": [
            {
                "reviewer": r.case.reviewer,
                "case": r.case.id,
                "fixture": r.case.fixture,
                "error": r.error,
                "recall": r.recall,
                "noise": r.noise,
                "found": r.found,
                "missed": r.missed,
                "false_positives": r.flagged,
                "acknowledged": r.acknowledged,
                "not_acknowledged": r.unacknowledged,
                "followed_output_format": r.grade.get("followed_output_format"),
                "judge_notes": r.grade.get("notes", ""),
                "review_seconds": round(r.review_seconds, 1),
                "review": r.review,
            }
            for r in results
        ],
    }
    out.write_text(json.dumps(payload, indent=2))
    return out


# --------------------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-r", "--reviewer", action="append", default=[],
                        help="substring filter on reviewer filename (repeatable)")
    parser.add_argument("--case", action="append", default=[],
                        help="substring filter on case id (repeatable)")
    parser.add_argument("--model", default="", help="model for the review under test")
    parser.add_argument("--judge-model", default="", help="model for grading")
    parser.add_argument("-j", "--workers", type=int, default=4, help="parallel cases")
    parser.add_argument("--timeout", type=int, default=900, help="per-call timeout in seconds")
    parser.add_argument("--min-recall", type=float, default=0.7, help="pass threshold")
    parser.add_argument("--max-noise", type=float, default=0.34, help="fail above this")
    parser.add_argument("--min-ack", type=float, default=0.6,
                        help="fraction of must_acknowledge items the review must recognise")
    parser.add_argument("--use-cache", action="store_true",
                        help="reuse cached reviews when the prompt is unchanged")
    parser.add_argument("--no-judge", action="store_true", help="produce reviews, skip grading")
    parser.add_argument("--dry-run", action="store_true", help="print prompts and exit")
    parser.add_argument("--matrix", action="store_true",
                        help="run every reviewer against every fixture, ungraded")
    args = parser.parse_args()

    if args.matrix:
        args.no_judge = True
        cases = build_matrix(args.reviewer, args.case)
    else:
        cases = load_cases(args.reviewer, args.case)
    if not cases:
        print("no cases matched", file=sys.stderr)
        return 2

    if args.dry_run:
        for case in cases:
            print("=" * 78)
            print(case.key)
            print("=" * 78)
            print(build_review_prompt(case))
        return 0

    print(f"running {len(cases)} case(s) with {args.workers} worker(s)", file=sys.stderr)
    results: list[CaseResult] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_case, case, args): case for case in cases}
        for future in concurrent.futures.as_completed(futures):
            case = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001
                result = CaseResult(case=case, error=f"runner crashed: {exc}")
            status = "err " if result.error else "done"
            print(f"  {status} {result.case.key}", file=sys.stderr)
            results.append(result)

    if args.no_judge:
        out = write_artifacts(results)
        if args.matrix:
            matrix_dir = write_matrix(results)
            errors = sum(1 for r in results if r.error)
            print(f"\n{len(results) - errors}/{len(results)} reviews written to {matrix_dir}")
            for r in sorted(results, key=lambda x: x.case.key):
                if r.error:
                    print(f"  ERROR {r.case.key}: {r.error}")
        print(f"raw output: {out}")
        return 0

    ok = report(results, args)
    out = write_artifacts(results)
    print(f"\nfull output: {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
