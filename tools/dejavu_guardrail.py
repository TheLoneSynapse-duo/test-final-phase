"""Local guardrail checker — the same evaluator CI runs.

    # check the manifests the adopted rule declares (the normal path)
    python tools/dejavu_guardrail.py check --rules .dejavu/rules --rule checkout-db-pool-budget --base origin/HEAD --head .

    # explicit path mode, for demonstrations and tests
    python tools/dejavu_guardrail.py check --rules .dejavu/rules \
        --rule checkout-db-pool-budget --head . --path demo/checkout-api/unsafe/deployment.yaml

    # the bundled demonstration fixtures (unsafe must FAIL, corrected must PASS)
    python tools/dejavu_guardrail.py demo --rules .dejavu/rules

Exit codes: 0 = PASS, 1 = FAIL (violation), 2 = NEEDS REVIEW / unusable rule / missing manifest.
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
    cross_file_issues,
    evaluate,
    find_rule,
    local_command,
    missing_manifest_verdict,
    parse_resources,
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
    """Skip files that are not about the rule's Deployment (keeps demo output focused)."""
    try:
        documents, _hpas, _issues = parse_resources("probe", content)
    except ManifestError:
        # Unreadable files are only reported when their path names the service.
        return target["deployment"] in content
    return any(document.name == target["deployment"] for document in documents)


def _print_verdict(verdict: dict, github: bool) -> None:
    calc = verdict.get("calculation") or {}
    flagged = verdict.get("flagged") or {}
    rule = verdict.get("rule") or {}
    evidence = verdict.get("evidence") or {}

    target = rule.get("target") or {}
    _out(f"rule {rule.get('rule_id')} v{rule.get('version')} · allocation {rule.get('allocation')} connections")
    if target:
        _out(f"deployment: {target.get('namespace')}/{target.get('deployment')}/{target.get('container')}")
    _out(f"{verdict['verdict']}: {verdict['file']['path']}")
    if calc:
        _out(f"  calculation: {calc['math']}")
        _out(f"  peak pods: {calc['planned_pods']} ({calc['surge_reason']})")
        _out(f"  change vs base: {(verdict.get('change') or {}).get('summary')}")
    if flagged:
        _out(f"  offending setting: {flagged['setting']} at line {flagged['line_number']}: {flagged['text']}")
    if evidence.get("quote"):
        _out(f"  source incident {evidence.get('incident_id')}: \"{evidence['quote'].strip()}\"")
    if calc.get("suggestion") and verdict["verdict"] == "FAIL":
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
        "Checked manifests: " + ", ".join(f"`{path}`" for path in rule.get("manifests") or []),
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


def _declared_path_problems(rule: dict) -> List[dict]:
    """The rule must name exactly which files CI checks."""
    paths = rule.get("manifests") or []
    problems: List[dict] = []
    if not paths:
        problems.append({
            "code": "no-manifests",
            "message": "the rule declares no manifest paths, so CI cannot know which file to check",
        })
    if len(set(paths)) != len(paths):
        problems.append({
            "code": "duplicate-manifest-path",
            "message": f"the rule declares the same manifest more than once: {paths}",
        })
    for entry in paths:
        invalid = (
            not isinstance(entry, str)
            or entry.startswith("/")
            or ".." in Path(entry).parts
            or not entry.lower().endswith(YAML_SUFFIXES)
        )
        if invalid:
            problems.append({
                "code": "invalid-manifest-path",
                "message": f"declared manifest {entry!r} must be a repository-relative .yaml/.yml path",
            })
    return problems


def _dispatch(args, github: bool) -> int:
    head = Path(args.head).resolve()
    rules_dir = Path(args.rules)
    if not rules_dir.is_absolute():
        rules_dir = (Path.cwd() / rules_dir).resolve()
    base = Path(args.base) if args.base else None

    try:
        loaded = find_rule(args.rule, args.version, rules_dir)
    except RuleError as exc:
        _out(f"::error title=DejaVu guardrail: rule unavailable::{exc}" if github else f"RULE UNAVAILABLE: {exc}")
        return 2

    rule = loaded.rule

    if args.path:
        # Explicit path mode (demonstrations, tests): the caller names the files.
        patterns = list(args.path)
        relative_paths = [
            p for p in _candidate_files(head, patterns)
            if _mentions_target(_read_head(head, p), rule["target"])
        ]
        if not relative_paths:
            _out(
                "::error title=DejaVu guardrail: service not found::"
                f"no Deployment {rule['target']['deployment']!r} matched {patterns} under {head}"
                if github else
                f"NO TARGET: no Deployment {rule['target']['deployment']!r} matched {patterns} under {head}"
            )
            return 2
        return _evaluate_paths(rule, relative_paths, head, base, args, github)

    # Normal mode: exactly the manifests the trusted rule declares.
    problems = _declared_path_problems(rule)
    if problems:
        verdict = evaluate(rule, path="(rule manifests)", content="", revision="rule")
        verdict = {
            **verdict,
            "verdict": "NEEDS_REVIEW",
            "message": "REVIEW REQUIRED — " + " ".join(p["message"] for p in problems),
            "checks": problems,
            "calculation": None,
            "file": {"path": "(rule manifests)", "revision": None},
        }
        _print_verdict(verdict, github)
        return 2

    relative_paths = list(rule["manifests"])
    missing: List[dict] = []
    contents: dict = {}
    for relative in relative_paths:
        target = head / relative
        if not target.exists():
            missing.append(missing_manifest_verdict(rule, relative))
            continue
        try:
            contents[relative] = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            missing.append(missing_manifest_verdict(rule, relative, detail=(
                f"the rule declares {relative}, but it could not be read ({exc.__class__.__name__}: {exc})"
            )))

    if missing:
        for verdict in missing:
            _print_verdict(verdict, github)
        return 2

    # Ambiguity that spans files: two definitions of one identity, or an HPA
    # owning the replica count, is a review — not a verdict from one file.
    manifests = []
    for relative, content in contents.items():
        try:
            deployments, hpas, issues = parse_resources(relative, content)
        except ManifestError as exc:
            deployments, hpas, issues = [], [], [{"code": "unreadable-manifest", "message": str(exc), "path": relative}]
        manifests.append({"path": relative, "deployments": deployments, "hpas": hpas, "issues": issues})

    issues = cross_file_issues(rule, manifests)
    for entry in manifests:
        issues.extend(entry["issues"])

    if issues:
        verdict = {
            "verdict": "NEEDS_REVIEW",
            "message": "REVIEW REQUIRED — " + " ".join(issue["message"] for issue in issues),
            "rule": {
                "rule_id": rule.get("rule_id"),
                "version": rule.get("version"),
                "allocation": (rule.get("allocation") or {}).get("connections"),
            },
            "file": {"path": relative_paths[0], "revision": None},
            "calculation": None,
            "flagged": None,
            "checks": issues,
            "evidence": {
                "incident_id": (rule.get("incident") or {}).get("id"),
                "quote": (rule.get("evidence") or {}).get("quote"),
            },
            "assumptions": list(rule.get("assumptions") or []),
            "local_command": local_command(rule),
        }
        _print_verdict(verdict, github)
        return 2

    # A declared manifest that holds something else (an HPA for another service,
    # a ConfigMap) is fine; a set with no target Deployment at all is not.
    target_paths = [p for p in relative_paths if _mentions_target(contents[p], rule["target"])]
    if not target_paths:
        verdict = {
            "verdict": "NEEDS_REVIEW",
            "message": "REVIEW REQUIRED — none of the rule's declared manifests contains the "
                       f"Deployment {rule['target']['namespace']}/{rule['target']['deployment']}",
            "rule": {
                "rule_id": rule.get("rule_id"),
                "version": rule.get("version"),
                "allocation": (rule.get("allocation") or {}).get("connections"),
            },
            "file": {"path": relative_paths[0], "revision": None},
            "calculation": None,
            "flagged": None,
            "checks": [{
                "code": "no-deployment",
                "message": "the declared files contain no Deployment named "
                           f"{rule['target']['deployment']} in namespace {rule['target']['namespace']}",
            }],
            "evidence": {
                "incident_id": (rule.get("incident") or {}).get("id"),
                "quote": (rule.get("evidence") or {}).get("quote"),
            },
            "assumptions": list(rule.get("assumptions") or []),
            "local_command": local_command(rule),
        }
        _print_verdict(verdict, github)
        return 2

    return _evaluate_paths(rule, target_paths, head, base, args, github)


def _evaluate_paths(rule, relative_paths, head, base, args, github) -> int:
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

    if args.result_file:
        try:
            result = _build_result_payload(rule, verdicts)
            Path(args.result_file).write_text(json.dumps(result, indent=2), encoding="utf-8")
        except OSError as exc:
            _out(f"warning: could not write result file: {exc}")

    verdict_names = {v["verdict"] for v in verdicts}
    if "FAIL" in verdict_names:
        return 1
    if "NEEDS_REVIEW" in verdict_names:
        return 2
    return 0


def _build_result_payload(rule, verdicts) -> dict:
    """Build a structured result payload for the notification service."""
    # Use the first verdict (there should usually be one)
    verdict = verdicts[0] if verdicts else {}
    calc = verdict.get("calculation") or {}
    flagged = verdict.get("flagged") or {}
    evidence = verdict.get("evidence") or {}
    rule_data = verdict.get("rule") or {}

    # Determine check_state and conclusion from verdict
    if verdict.get("verdict") == "FAIL":
        check_state = "blocked"
        conclusion = "failure"
    elif verdict.get("verdict") == "PASS":
        check_state = "passed"
        conclusion = "success"
    elif verdict.get("verdict") == "NEEDS_REVIEW":
        check_state = "review_required"
        conclusion = "neutral"
    else:
        check_state = "unknown"
        conclusion = None

    return {
        "check_state": check_state,
        "conclusion": conclusion,
        "summary": verdict.get("message", "Check completed"),
        "calculation": calc.get("math"),
        "suggested_math": calc.get("suggested_pool_size"),
        "suggested_setting": "DB_POOL_SIZE",
        "allocation": rule.get("allocation", {}).get("connections"),
        "peak_pods": calc.get("planned_pods"),
        "offending_file": flagged.get("path"),
        "offending_line": flagged.get("line_number"),
        "offending_text": flagged.get("text"),
        "incident_id": evidence.get("incident_id"),
        "evidence_quote": evidence.get("quote"),
        "local_command": verdict.get("local_command"),
    }


def _run_notify(args, github: bool) -> int:
    """Post check events to the notification service.

    The notify command consumes a result file written by the check command
    (--result-file) when --github is set, or evaluates the unsafe fixture for
    demonstration purposes.
    """
    import urllib.request
    import json
    import os

    app_url = args.app_url.rstrip("/")
    secret = args.secret
    rules_dir = Path(args.rules)
    rule_id = args.rule

    # Load the rule
    from app.guardrails.rules import find_rule, default_rule_dir
    try:
        loaded = find_rule(rule_id, None, default_rule_dir())
    except Exception as exc:
        print(f"Error loading rule {rule_id}: {exc}", file=sys.stderr)
        return 1

    rule_version = loaded.rule.get("version", 1)

    # Get GitHub context values (when --github is set or in GitHub Actions)
    if github or os.environ.get("GITHUB_ACTIONS"):
        commit_sha = os.environ.get("GITHUB_SHA", "") or "unknown"
        pull_request = os.environ.get("GITHUB_PULL_REQUEST_NUMBER", "") or ""
        workflow_run_id = os.environ.get("GITHUB_RUN_ID", "") or ""
        workflow_run_attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "1") or "1")
    else:
        # Local mode: use git to get the commit SHA
        commit_sha = _git("rev-parse", "HEAD") or "unknown"
        pull_request = ""
        workflow_run_id = ""
        workflow_run_attempt = 1

    # Read result from file if provided, otherwise evaluate the unsafe fixture
    result_file = args.result_file
    if result_file and Path(result_file).exists():
        result = json.loads(Path(result_file).read_text(encoding="utf-8"))
        check_state = result.get("check_state", "unknown")
        conclusion = result.get("conclusion")
        summary = result.get("summary", "Check completed")
        calculation = result.get("calculation")
        suggested_math = result.get("suggested_math")
        suggested_setting = result.get("suggested_setting")
        allocation = result.get("allocation")
        peak_pods = result.get("peak_pods")
        offending_file = result.get("offending_file")
        offending_line = result.get("offending_line")
        offending_text = result.get("offending_text")
        local_command = result.get("local_command")
        incident_id = result.get("incident_id")
        evidence_quote = result.get("evidence_quote")
    else:
        # Fall back to evaluating the unsafe fixture for demonstration
        from app.guardrails.evaluator import evaluate as run_evaluate

        unsafe_path = Path("demo/checkout-api/unsafe/deployment.yaml")
        if unsafe_path.exists():
            unsafe_content = unsafe_path.read_text(encoding="utf-8")
            base_path_obj = Path("demo/checkout-api/base/deployment.yaml")
            if base_path_obj.exists():
                base_content = base_path_obj.read_text(encoding="utf-8")
            else:
                base_content = None

            verdict = run_evaluate(
                loaded.rule,
                path="demo/checkout-api/unsafe/deployment.yaml",
                content=unsafe_content,
                base_path="demo/checkout-api/base/deployment.yaml",
                base_content=base_content,
            )

            check_state = "blocked" if verdict["verdict"] == "FAIL" else "passed"
            conclusion = "failure" if verdict["verdict"] == "FAIL" else "success"
            summary = verdict.get("message", "Check completed")
            calculation = None
            suggested_math = None
            if isinstance(verdict.get("calculation"), dict):
                calculation = verdict["calculation"].get("math")
                suggested_math = verdict["calculation"].get("suggested_pool_size")
            allocation = suggested_math
            peak_pods = verdict.get("calculation", {}).get("planned_pods")
            offending_file = verdict.get("flagged", {}).get("path") or "deploy/prod/checkout-api/deployment.yaml"
            offending_line = verdict.get("flagged", {}).get("line_number")
            offending_text = verdict.get("flagged", {}).get("text")
            local_command = f"python tools/dejavu_guardrail.py check --rules {args.rules} --rule {rule_id} --head ."
            incident_id = verdict.get("evidence", {}).get("incident_id")
            evidence_quote = verdict.get("evidence", {}).get("quote")
        else:
            check_state = "unknown"
            conclusion = None
            summary = "No check result available"
            calculation = None
            suggested_math = None
            suggested_setting = None
            allocation = None
            peak_pods = None
            offending_file = None
            offending_line = None
            offending_text = None
            local_command = None
            incident_id = None
            evidence_quote = None

    # Build the event payload (do NOT include the secret in the event content)
    event = {
        "service": loaded.rule.get("target", {}).get("deployment", "checkout-api"),
        "environment": loaded.rule.get("target", {}).get("namespace", "prod"),
        "pull_request": pull_request,
        "commit_sha": commit_sha,
        "workflow_run_id": workflow_run_id,
        "workflow_run_attempt": workflow_run_attempt,
        "rule_id": rule_id,
        "rule_version": rule_version,
        "check_state": check_state,
        "conclusion": conclusion,
        "summary": summary,
        "offending_file": offending_file,
        "offending_line": offending_line,
        "offending_text": offending_text,
        "calculation": calculation,
        "suggested_math": suggested_math,
        "suggested_setting": suggested_setting or "DB_POOL_SIZE",
        "allocation": allocation,
        "peak_pods": peak_pods,
        "incident_id": incident_id,
        "evidence_quote": evidence_quote,
        "local_command": local_command,
    }

    # Post to the notification service with proper auth header
    url = f"{app_url}/api/guardrails/notifications/ingest"
    data = json.dumps(event).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Notification-Secret": secret,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
            print(f"Notification event posted: {json.dumps(result, indent=2)}")
            return 0
    except urllib.error.HTTPError as e:
        print(f"HTTP error posting notification: {e.code} {e.reason}", file=sys.stderr)
        print(e.read().decode("utf-8"), file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error posting notification: {e}", file=sys.stderr)
        return 1


def _run_demo(args) -> int:
    """Explicit demonstration: the bundled fixtures, never scanned by CI."""
    head = ROOT
    rules_dir = Path(args.rules)
    if not rules_dir.is_absolute():
        rules_dir = (Path.cwd() / rules_dir).resolve()
    try:
        rule = find_rule(args.rule, args.version, rules_dir).rule
    except RuleError as exc:
        _out(f"RULE UNAVAILABLE: {exc}")
        return 2

    cases = [
        ("unsafe rollout", "demo/checkout-api/unsafe/deployment.yaml", "FAIL"),
        ("corrected rollout", "demo/checkout-api/fixed/deployment.yaml", "PASS"),
    ]
    verdicts = []
    mismatches = []
    for label, relative, expected in cases:
        base_content = (head / "demo/checkout-api/base/deployment.yaml").read_text(encoding="utf-8")
        verdict = evaluate(
            rule,
            path=relative,
            content=(head / relative).read_text(encoding="utf-8"),
            base_path="demo/checkout-api/base/deployment.yaml",
            base_content=base_content,
            revision=relative,
        )
        verdicts.append(verdict)
        _out(f"[demo] {label}")
        _print_verdict(verdict, github=False)
        if verdict["verdict"] != expected:
            mismatches.append(f"{relative}: expected {expected}, got {verdict['verdict']}")

    _out("demonstration fixtures are not part of the CI manifest set: "
         f"{', '.join(rule.get('manifests') or [])}")
    if mismatches:
        _out("DEMO MISMATCH: " + "; ".join(mismatches))
        return 1
    _out("DEMO OK: unsafe fails, corrected passes under rule "
         f"{rule['rule_id']} v{rule['version']} and allocation {rule['allocation']['connections']}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate a Kubernetes Deployment against an adopted DejaVu capacity rule.")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="evaluate the rule's declared manifests")
    check.add_argument("--rules", default=".dejavu/rules", help="rule directory (CI: from the base branch)")
    check.add_argument("--rule", required=True, help="rule id")
    check.add_argument("--version", type=int, default=None, help="rule version (default: newest)")
    check.add_argument("--head", default=".", help="directory containing the proposed revision")
    check.add_argument("--base", default=None, help="base revision: a directory or a git ref (e.g. origin/main)")
    check.add_argument(
        "--path",
        action="append",
        default=None,
        help="explicit glob(s) relative to --head for demonstrations/tests; "
             "default: the manifest paths declared by the rule",
    )
    check.add_argument("--json", action="store_true", help="print the verdicts as JSON")
    check.add_argument("--github", action="store_true", help="emit GitHub Actions annotations (auto in Actions)")
    check.add_argument("--summary-file", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    check.add_argument("--result-file", default=None, help="write structured check result to this file for notify")


    demo = sub.add_parser("demo", help="run the bundled demonstration fixtures")
    demo.add_argument("--rules", default=".dejavu/rules")
    demo.add_argument("--rule", default="checkout-db-pool-budget")
    demo.add_argument("--version", type=int, default=None)

    notify = sub.add_parser("notify", help="post check events to the notification service")
    notify.add_argument("--rules", default=".dejavu/rules")
    notify.add_argument("--rule", default="checkout-db-pool-budget")
    notify.add_argument("--app-url", required=True, help="base URL of the notification service")
    notify.add_argument("--secret", required=True, help="NOTIFICATION_SECRET for authentication")
    notify.add_argument("--result-file", default=None, help="path to the check result JSON file (from --result-file)")
    notify.add_argument("--github", action="store_true", help="read GitHub Actions context for PR/run metadata")

    args = parser.parse_args(argv)
    github = bool(getattr(args, "github", False) or os.environ.get("GITHUB_ACTIONS"))

    if args.command == "demo":
        return _run_demo(args)
    if args.command == "notify":
        return _run_notify(args, github)
    return _dispatch(args, github)


if __name__ == "__main__":
    sys.exit(main())
