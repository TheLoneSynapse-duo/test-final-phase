"""Local guardrail checker — the same evaluator CI runs.

    # check the working tree against the adopted rule and HEAD's version of the file
    python tools/dejavu_guardrail.py check --rules .dejavu/rules --base origin/HEAD --head .

    # check one prepared fixture
    python tools/dejavu_guardrail.py check --rules .dejavu/rules \
        --path demo/checkout-api/unsafe/deployment.yaml --head .

Exit codes: 0 = PASS, 1 = FAIL (violation), 2 = NEEDS REVIEW / unusable rule.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.guardrails import (  # noqa: E402
    ManifestError,
    RuleError,
    evaluate,
    find_rule,
    local_command,
    parse_documents,
)

YAML_SUFFIXES = (".yaml", ".yml")

# The verdict text uses proper typography; a Windows console may be cp1252.
_CONSOLE_MAP = {
    "×": "x", "→": "->", "·": "|", "≤": "<=", "≥": ">=",
    "—": "-", "–": "-", "…": "...", "“": '"', "”": '"', "’": "'", "‘": "'",
}


def _out(text: str = "") -> None:
    printable = str(text)
    for source, replacement in _CONSOLE_MAP.items():
        printable = printable.replace(source, replacement)
    try:
        print(printable)
    except UnicodeEncodeError:
        print(printable.encode("ascii", "replace").decode("ascii"))


def _read_head(head: Path, relative: str) -> str:
    return (head / relative).read_text(encoding="utf-8")


def _read_base(base: Path, relative: str) -> Optional[str]:
    """Base content from a directory or a git ref; None when the file is new."""
    if base.is_dir():
        candidate = base / relative
        return candidate.read_text(encoding="utf-8") if candidate.exists() else None
    result = subprocess.run(
        ["git", "show", f"{base.as_posix()}:{relative}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout if result.returncode == 0 else None


def _candidate_files(head: Path, patterns: List[str]) -> Iterable[str]:
    seen = set()
    for pattern in patterns:
        for path in sorted(head.glob(pattern)):
            if not path.is_file() or path.suffix.lower() not in YAML_SUFFIXES:
                continue
            relative = path.relative_to(head).as_posix()
            if relative.startswith(".dejavu/") or "/node_modules/" in relative:
                continue
            if relative in seen:
                continue
            seen.add(relative)
            yield relative


def _mentions_target(content: str, target: dict) -> bool:
    """Skip files that are not about the rule's Deployment (keeps CI output focused)."""
    try:
        documents, _ = parse_documents("probe", content)
    except ManifestError:
        # Unreadable files are only reported when their path names the service.
        return target["deployment"] in content
    return any(
        document.kind == "Deployment"
        and document.name == target["deployment"]
        for document in documents
    )


def _print_verdict(verdict: dict, github: bool) -> None:
    calc = verdict.get("calculation") or {}
    flagged = verdict.get("flagged") or {}
    rule = verdict.get("rule") or {}
    evidence = verdict.get("evidence") or {}

    _out(f"rule {rule.get('rule_id')} v{rule.get('version')} · allocation {rule.get('allocation')} connections")
    _out(f"{verdict['verdict']}: {verdict['file']['path']}")
    if calc:
        _out(f"  calculation: {calc['math']}")
        _out(f"  peak pods: {calc['planned_pods']} ({calc['surge_reason']})")
        _out(f"  change vs base: {(verdict.get('change') or {}).get('summary')}")
    if flagged:
        _out(f"  offending setting: {flagged['setting']} at line {flagged['line_number']}: {flagged['text']}")
    if evidence.get("quote"):
        _out(f"  source incident {evidence.get('incident_id')}: \"{evidence['quote'].strip()}\"")
    if calc.get("suggestion"):
        _out(f"  budget-compatible fix: {calc['suggestion']['setting']} -> {calc['suggested_math']}")
    for check in verdict.get("checks") or []:
        _out(f"  {check['code']}: {check['message']}")
    _out(f"  verify locally: {local_command(rule)}")
    _out()

    if github:
        for line in _annotations(verdict):
            _out(line)


def _annotations(verdict: dict) -> List[str]:
    calc = verdict.get("calculation") or {}
    flagged = verdict.get("flagged") or {}
    rule = verdict.get("rule") or {}
    evidence = verdict.get("evidence") or {}
    if verdict["verdict"] == "FAIL" and flagged:
        fix = calc.get("suggestion") or {}
        return [
            f"::error file={flagged['path']},line={flagged['line_number']},"
            f"title=DejaVu guardrail: pool demand exceeds allocation::"
            f"{calc['math']} (rule {rule['rule_id']} v{rule['version']}, incident {evidence.get('incident_id')}). "
            f"Suggested fix: {fix.get('setting')} for {calc.get('suggested_math')}. Throughput still needs verification."
        ]
    if verdict["verdict"] == "NEEDS_REVIEW":
        return [
            "::error title=DejaVu guardrail: review required::"
            + " ".join(check["message"] for check in verdict.get("checks") or [])
        ]
    return []


def _summary_markdown(verdicts: List[dict], rule: dict) -> str:
    lines = [
        f"## DejaVu guardrail — `{rule['rule_id']}` v{rule['version']}",
        f"Allocation: **{rule['allocation']['connections']}** connections · incident `{rule['incident']['id']}`",
        "",
        "| File | Verdict | Calculation |",
        "| --- | --- | --- |",
    ]
    for verdict in verdicts:
        calc = verdict.get("calculation") or {}
        lines.append(
            f"| `{verdict['file']['path']}` | **{verdict['verdict']}** | {calc.get('math') or '—'} |"
        )
    lines.append("")
    lines.append(f"> {rule['evidence']['quote'].strip()}")
    lines.append("")
    lines.append("```bash")
    lines.append(local_command(rule))
    lines.append("```")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate a Kubernetes Deployment against an adopted DejaVu capacity rule.")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="evaluate proposed manifests")
    check.add_argument("--rules", default=".dejavu/rules", help="rule directory (CI: from the base branch)")
    check.add_argument("--rule", required=True, help="rule id")
    check.add_argument("--version", type=int, default=None, help="rule version (default: newest)")
    check.add_argument("--head", default=".", help="directory containing the proposed revision")
    check.add_argument("--base", default=None, help="base revision: a directory or a git ref (e.g. origin/main)")
    check.add_argument(
        "--path",
        action="append",
        default=None,
        help="glob(s) relative to --head; default: every YAML file under --head",
    )
    check.add_argument("--json", action="store_true", help="print the verdicts as JSON")
    check.add_argument("--github", action="store_true", help="emit GitHub Actions annotations (auto in Actions)")
    check.add_argument("--summary-file", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    args = parser.parse_args(argv)

    github = args.github or bool(os.environ.get("GITHUB_ACTIONS"))
    head = Path(args.head).resolve()
    rules_dir = Path(args.rules)
    if not rules_dir.is_absolute():
        rules_dir = (Path.cwd() / rules_dir).resolve()
    base = Path(args.base) if args.base and Path(args.base).exists() else (Path(args.base) if args.base else None)

    try:
        loaded = find_rule(args.rule, args.version, rules_dir)
    except RuleError as exc:
        _out(f"::error title=DejaVu guardrail: rule unavailable::{exc}" if github else f"RULE UNAVAILABLE: {exc}")
        return 2

    rule = loaded.rule
    patterns = args.path or ["**/*.yaml", "**/*.yml"]
    relative_paths = [p for p in _candidate_files(head, patterns) if _mentions_target(_read_head(head, p), rule["target"])]

    if not relative_paths:
        _out("::error title=DejaVu guardrail: service not found::"
             f"no Deployment {rule['target']['deployment']!r} found in {head}" if github else
             f"NO TARGET: no Deployment {rule['target']['deployment']!r} found under {head}")
        return 2

    verdicts = []
    for relative in relative_paths:
        base_content = _read_base(base, relative) if base else None
        verdict = evaluate(
            rule,
            path=relative,
            content=_read_head(head, relative),
            base_path=relative,
            base_content=base_content,
            revision=relative,
        )
        verdicts.append(verdict)

    if args.json:
        print(json.dumps({"rule": rule["rule_id"], "version": rule["version"], "verdicts": verdicts}, indent=2))
    else:
        for verdict in verdicts:
            _print_verdict(verdict, github)

    if args.summary_file:
        try:
            Path(args.summary_file).write_text(_summary_markdown(verdicts, rule) + "\n", encoding="utf-8")
        except OSError as exc:
            _out(f"warning: could not write summary: {exc}")

    verdict_names = {v["verdict"] for v in verdicts}
    if "FAIL" in verdict_names:
        return 1
    if "NEEDS_REVIEW" in verdict_names:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
