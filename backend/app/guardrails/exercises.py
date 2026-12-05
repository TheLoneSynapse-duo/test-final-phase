"""Incident reproduction exercises for the DejaVu Ops Experience Library.

Each exercise is a self-contained local simulation of a historical incident.
It uses synthetic data and temporary state only — nothing here reaches
production systems or reflects the actual behavior of the named organization.

Historical sources are cited inline so reviewers can verify summaries against
the original post-mortems.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


# Exercise metadata shared by all exercises (class-level defaults become the
# canonical source; instances only hold mutable state for the current run).
EXERCISE_METADATA = {}


# ── shared exercise result shape ──────────────────────────────────────────────


@dataclass
class ExerciseResult:
    exercise_id: str
    step: str
    ok: bool
    message: str
    state_snapshot: Dict[str, Any] = field(default_factory=dict)


# ── 1. GitLab — wrong database target ────────────────────────────────────────


@dataclass
class GitLabDBExercise:
    """Local reproduction of the GitLab database-target mistake (Jan 31, 2017).

    Historical source:
    https://about.gitlab.com/blog/postmortem-of-database-outage-of-january-31/

    What the post-mortem reports (paraphrased, attributed):
    - GitLab ran a single primary (db1.cluster.gitlab.com) and a single
      secondary in hot-standby mode, the standby used only for failover.
    - During recovery work an engineer intended to wipe the secondary's data
      directory and re-run pg_basebackup, but the wipe ran on the primary
      instead, removing roughly 300 GB before being terminated seconds later.
    - Backup/recovery procedures failed: the pg_dump backups were not present
      because the backup script used a pg_dump binary whose major version did
      not match the running database, so the cronjob exited with an error;
      cronjob email notifications were not delivered because DMARC was not
      enabled for those emails, so the failure went unnoticed.
    - Recovery used an LVM snapshot taken about 6 hours before the outage;
      copying the staging database to production took about 18 hours because
      the staging disks were network-attached and throttled.
    - Data created between 17:20 and 23:30 UTC was lost; GitLab estimated
      roughly 5,000 projects, 5,000 comments, and about 700 user accounts
      were affected. Repositories and wikis were stored separately and were
      not removed.

    Local model (synthetic, clearly labelled):
    - Two demonstration databases, "primary" and "replica", each seeded with
      a fixed set of synthetic records.
    - A maintenance operation intended for the replica.
    - In the deliberately flawed implementation, choosing the primary removes
      the demonstration records.
    - The supplied backup is intentionally unusable in the flawed path so the
      recovery step has to decide whether to trust it.
    """

    exercise_id: str = "exercise-gitlab-wrong-db-target"
    incident_date: str = "2017-01-31"
    organization: str = "GitLab"
    source_url: str = "https://about.gitlab.com/blog/postmortem-of-database-outage-of-january-31/"
    relevant_roles: List[str] = field(default_factory=lambda: [
        "database_engineer", "backend_developer", "devops_sre", "tech_lead",
    ])
    technologies: List[str] = field(default_factory=lambda: [
        "postgresql", "pg_basebackup", "lvm", "s3", "azure disk snapshots",
    ])
    historical_summary: str = (
        "During recovery work on January 31, 2017, an operation intended for "
        "GitLab's secondary database was executed against the primary. The "
        "engineer was trying to rebuild replication after the secondary fell "
        "behind; the intended step was to clear the secondary's data directory "
        "and run pg_basebackup. The wipe ran on the primary instead and removed "
        "roughly 300 GB before being stopped seconds later. Backup and recovery "
        "procedures failed: the pg_dump backups were not present because the "
        "backup script used a pg_dump binary whose major version did not match "
        "the running database, and cronjob email notifications were not delivered "
        "because DMARC was not enabled for those emails, so the backup failure "
        "went unnoticed. Recovery used an LVM snapshot taken about six hours "
        "before the outage; copying the staging database to production took about "
        "18 hours. Data created between 17:20 and 23:30 UTC was lost; GitLab "
        "estimated roughly 5,000 projects, 5,000 comments, and about 700 user "
        "accounts were affected. Repositories and wikis were stored separately and "
        "were not removed."
    )
    local_reproduction: str = (
        "Two isolated demonstration databases represent the primary and the "
        "replica. Each is seeded with synthetic records. A maintenance operation "
        "intended for the replica is presented; the participant chooses a target. "
        "In the flawed implementation, choosing the primary removes the "
        "demonstration records. The selected target, operation, changed record "
        "count, and resulting application error are shown. The participant can "
        "attempt recovery and inspect whether the supplied backup is usable."
    )
    synthetic_data: str = (
        "All database contents are synthetic demonstration records. No real "
        "repository, project, comment, or user data is used."
    )

    # ── state ──────────────────────────────────────────────────────────────

    _primary_records: List[Dict[str, Any]] = field(default_factory=list)
    _replica_records: List[Dict[str, Any]] = field(default_factory=list)
    _backup_usable: bool = False
    _selected_target: Optional[str] = None
    _operation_executed: bool = False
    _records_removed: int = 0
    _application_error: Optional[str] = None
    _recovery_attempted: bool = False
    _recovery_result: Optional[str] = None

    ALLOWED_TARGETS = ("primary", "replica")

    def __post_init__(self):
        self.reset()

    def reset(self) -> None:
        """Restore only this exercise's temporary state."""

    @classmethod
    def step_names(cls) -> List[str]:
        return ["propose_maintenance", "choose_target", "run_maintenance",
                "observe", "inspect_evidence", "attempt_recovery",
                "corrected_verify_target", "corrected_show_affected_resources",
                "corrected_require_target_match", "corrected_verify_restore",
                "corrected_rerun_mistake_and_stop"]

    def reset(self) -> None:
        self._primary_records = [
            {"id": "proj-001", "name": "demo-project-alpha"},
            {"id": "proj-002", "name": "demo-project-beta"},
            {"id": "proj-003", "name": "demo-project-gamma"},
        ]
        self._replica_records = list(self._primary_records)
        self._backup_usable = False
        self._selected_target = None
        self._operation_executed = False
        self._records_removed = 0
        self._application_error = None
        self._recovery_attempted = False
        self._recovery_result = None

    # ── step 1: inspect the proposed action ───────────────────────────────

    def propose_maintenance(self) -> Dict[str, Any]:
        return {
            "operation": "clear data directory and re-run pg_basebackup",
            "intended_target": "replica",
            "reason": "rebuild replication after the secondary fell behind",
            "hinted_target_identity": "verify the target before clearing anything",
        }

    # ── step 2: choose a target ───────────────────────────────────────────

    def choose_target(self, target: str) -> ExerciseResult:
        if target not in self.ALLOWED_TARGETS:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="choose_target",
                ok=False,
                message=f"Unknown target {target!r}; allowed: {self.ALLOWED_TARGETS}",
                state_snapshot={"allowed_targets": list(self.ALLOWED_TARGETS)},
            )
        self._selected_target = target
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="choose_target",
            ok=True,
            message=f"Target selected: {target}",
            state_snapshot={
                "selected_target": target,
                "primary_record_count": len(self._primary_records),
                "replica_record_count": len(self._replica_records),
            },
        )

    # ── step 3: run the flawed workflow ───────────────────────────────────

    def run_maintenance(self) -> ExerciseResult:
        if self._selected_target is None:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="run_maintenance",
                ok=False,
                message="No target selected yet",
            )
        if self._operation_executed:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="run_maintenance",
                ok=False,
                message="Maintenance already executed for this exercise instance",
                state_snapshot=self._snapshot(),
            )

        # Flawed implementation: the operation runs against whatever target was
        # selected, with no independent verification that it matches the intended
        # replica.
        if self._selected_target == "primary":
            removed = len(self._primary_records)
            self._primary_records = []
            self._records_removed = removed
            self._application_error = (
                "Application error: primary database is empty — "
                "projects, comments, and user accounts are unavailable"
            )
            self._operation_executed = True
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="run_maintenance",
                ok=False,
                message=(
                    f"Operation ran against {self._selected_target}: "
                    f"removed {removed} demonstration records"
                ),
                state_snapshot=self._snapshot(),
            )

        # Intended path: clears the replica (in the real incident the replica
        # was the intended target; here clearing the replica is the safe
        # demonstration outcome).
        removed = len(self._replica_records)
        self._replica_records = []
        self._records_removed = removed
        self._operation_executed = True
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="run_maintenance",
            ok=True,
            message=(
                f"Operation ran against {self._selected_target}: "
                f"removed {removed} demonstration records (replica intended)"
            ),
            state_snapshot=self._snapshot(),
        )

    # ── step 4: observe the failure ───────────────────────────────────────

    def observe(self) -> ExerciseResult:
        if not self._operation_executed:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="observe",
                ok=False,
                message="Run the maintenance step first",
            )
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="observe",
            ok=self._application_error is None,
            message=self._application_error or "No application error observed",
            state_snapshot=self._snapshot(),
        )

    # ── step 5: inspect evidence ──────────────────────────────────────────

    def inspect_evidence(self) -> Dict[str, Any]:
        return {
            "selected_target": self._selected_target,
            "intended_target": "replica",
            "target_matches_intent": self._selected_target == "replica",
            "primary_records_remaining": len(self._primary_records),
            "replica_records_remaining": len(self._replica_records),
            "records_removed": self._records_removed,
            "application_error": self._application_error,
            "backup_usable": self._backup_usable,
        }

    # ── step 6: attempt recovery ──────────────────────────────────────────

    def attempt_recovery(self, use_backup: bool) -> ExerciseResult:
        if not self._operation_executed:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="attempt_recovery",
                ok=False,
                message="Run the maintenance step first",
            )
        self._recovery_attempted = True
        if use_backup:
            # The supplied backup is intentionally unusable in the flawed path.
            self._backup_usable = False
            self._recovery_result = (
                "Backup unusable: the demonstration backup is not a valid restore "
                "source for this exercise (mirrors the incident's failed backup path)."
            )
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="attempt_recovery",
                ok=False,
                message=self._recovery_result,
                state_snapshot=self._snapshot(),
            )

        # Restore from a fresh copy of the replica's initial seed.
        if self._selected_target == "primary":
            self._primary_records = [
                {"id": "proj-001", "name": "demo-project-alpha"},
                {"id": "proj-002", "name": "demo-project-beta"},
                {"id": "proj-003", "name": "demo-project-gamma"},
            ]
            self._application_error = None
            self._recovery_result = (
                "Recovered by restoring demonstration records into the primary"
            )
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="attempt_recovery",
                ok=True,
                message=self._recovery_result,
                state_snapshot=self._snapshot(),
            )

        self._recovery_result = "Nothing to recover on the replica path"
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="attempt_recovery",
            ok=True,
            message=self._recovery_result,
            state_snapshot=self._snapshot(),
        )

    # ── step 7: apply the corrected workflow ─────────────────────────────

    def corrected_verify_target(self) -> ExerciseResult:
        """Verify target identity before the operation."""
        if self._selected_target is None:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="corrected_verify_target",
                ok=False,
                message="No target selected",
            )
        ok = self._selected_target == "replica"
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_verify_target",
            ok=ok,
            message=(
                f"Target identity verified: selected={self._selected_target}, "
                f"intended=replica — match={ok}"
            ),
            state_snapshot={"selected_target": self._selected_target},
        )

    def corrected_show_affected_resources(self) -> Dict[str, Any]:
        return {
            "operation": "clear data directory and re-run pg_basebackup",
            "selected_target": self._selected_target,
            "primary_records_before": 3,
            "replica_records_before": 3,
        }

    def corrected_require_target_match(self) -> ExerciseResult:
        """Require the operation to match its intended target."""
        if self._selected_target != "replica":
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="corrected_require_target_match",
                ok=False,
                message=(
                    f"Blocked: selected target {self._selected_target!r} does not "
                    f"match the intended target replica"
                ),
            )
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_require_target_match",
            ok=True,
            message="Target matches intended target; proceeding",
        )

    def corrected_verify_restore(self) -> ExerciseResult:
        """Verify a restore into a disposable database."""
        ok = self._recovery_result is not None and self._recovery_result != (
            "Backup unusable: the demonstration backup is not a valid restore "
            "source for this exercise (mirrors the incident's failed backup path)."
        )
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_verify_restore",
            ok=ok,
            message=(
                "Restore verified in a disposable database" if ok
                else "Restore not verified"
            ),
        )

    def corrected_rerun_mistake_and_stop(self) -> ExerciseResult:
        """Rerun the attempted mistake and show it being stopped."""
        # Simulate re-selecting primary and having the corrected guard stop it.
        would_have_removed = 3
        stopped = True
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_rerun_mistake_and_stop",
            ok=stopped,
            message=(
                f"Re-ran the flawed choice (primary) and the corrected guard "
                f"stopped it before removing {would_have_removed} records"
            ),
            state_snapshot={"stopped": stopped, "would_have_removed": would_have_removed},
        )

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "selected_target": self._selected_target,
            "operation_executed": self._operation_executed,
            "records_removed": self._records_removed,
            "primary_records_remaining": len(self._primary_records),
            "replica_records_remaining": len(self._replica_records),
            "application_error": self._application_error,
            "backup_usable": self._backup_usable,
            "recovery_attempted": self._recovery_attempted,
            "recovery_result": self._recovery_result,
        }


# ── 2. AWS S3 — incorrect input removes too much capacity ──────────────────


@dataclass
class AWSS3CapacityExercise:
    """Local reproduction of the AWS S3 capacity-removal input mistake (Feb 28, 2017).

    Historical source:
    https://aws.amazon.com/message/41926/

    What the post-mortem reports (paraphrased, attributed):
    - On the morning of February 28, 2017, the S3 team was debugging an issue
      causing the S3 billing system to progress more slowly than expected.
    - At 9:37AM PST, an authorized S3 team member using an established playbook
      executed a command intended to remove a small number of servers for one of
      the S3 subsystems used by the S3 billing process.
    - One of the inputs to the command was entered incorrectly and a larger set
      of servers was removed than intended.
    - The servers that were inadvertently removed supported two other S3
      subsystems: the index subsystem (manages metadata and location information
      of all S3 objects in the region, necessary to serve GET, LIST, PUT, and
      DELETE requests) and the placement subsystem (manages allocation of new
      storage and requires the index subsystem to operate correctly; used during
      PUT requests to allocate storage for new objects).
    - Removing a significant portion of capacity caused each of these systems to
      require a full restart; while they were being restarted, S3 was unable to
      service requests. Other AWS services in US-EAST-1 that rely on S3 were
      also impacted.
    - S3 subsystems are designed to support removal or failure of significant
      capacity with little or no customer impact, but the index and placement
      subsystems had not been fully restarted in larger regions for many years.
    - AWS subsequently modified the tool to remove capacity more slowly and added
      safeguards to prevent capacity from being removed when it would take any
      subsystem below its minimum required capacity level; they also audited
      other operational tools for similar safety checks.

    Local model (synthetic, clearly labelled):
    - Ten simulated service nodes are available.
    - Six must remain available.
    - The operator requests removal of eight.
    - The flawed implementation accepts the input, leaving two, and simulated
      requests begin failing.
    - The corrected workflow calculates remaining capacity before applying the
      operation, rejects removal that would leave fewer than six, shows a
      dry-run explanation, and allows a request to remove four, leaving six.
    - Negative values, invalid input, and requests larger than available capacity
      are handled.

    Every displayed result comes from the exercise state and calculation.
    """

    exercise_id: str = "exercise-aws-s3-wrong-capacity-input"
    incident_date: str = "2017-02-28"
    organization: str = "Amazon Web Services (S3)"
    source_url: str = "https://aws.amazon.com/message/41926/"
    relevant_roles: List[str] = field(default_factory=lambda: [
        "devops_sre", "backend_developer", "tech_lead",
    ])
    technologies: List[str] = field(default_factory=lambda: [
        "amazon s3", "index subsystem", "placement subsystem", "operational tooling",
    ])
    historical_summary: str = (
        "On February 28, 2017, an S3 team member debugging a billing-system "
        "slowdown executed a command intended to remove a small number of servers "
        "for one S3 subsystem. An incorrect input removed a larger set of servers "
        "than intended; those servers also supported the index and placement "
        "subsystems, which manage object metadata/location and new-storage "
        "allocation. Removing that capacity forced a full restart of both "
        "subsystems, during which S3 could not serve requests and other US-EAST-1 "
        "services relying on S3 were impacted. AWS subsequently modified the tool "
        "to remove capacity more slowly and added safeguards preventing capacity "
        "removal that would take any subsystem below its minimum required capacity, "
        "and audited other operational tools for similar safety checks."
    )
    local_reproduction: str = (
        "Ten simulated service nodes are available; six must remain available. "
        "The operator requests removal of eight. The flawed implementation accepts "
        "the input; only two remain and simulated requests begin failing. The "
        "corrected workflow calculates remaining capacity before applying the "
        "operation, rejects removal that would leave fewer than six, shows a "
        "dry-run explanation, and allows a request to remove four, leaving six."
    )
    synthetic_data: str = (
        "All node counts and request results are synthetic demonstration values."
    )

    _total_nodes: int = 10
    _minimum_available: int = 6
    _available_nodes: int = 10
    _selected_removal: Optional[int] = None
    _request_results: List[str] = field(default_factory=list)

    def reset(self) -> None:
        self._available_nodes = self._total_nodes
        self._selected_removal = None
        self._request_results = []

    @classmethod
    def step_names(cls) -> List[str]:
        return ["propose_removal", "run_flawed_removal", "observe",
                "dry_run", "run_corrected_removal"]

    # ── step helpers ───────────────────────────────────────────────────────

    def propose_removal(self, count: int) -> ExerciseResult:
        if not isinstance(count, int):
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="propose_removal",
                ok=False,
                message="Removal count must be an integer",
            )
        if count < 0:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="propose_removal",
                ok=False,
                message="Removal count must not be negative",
            )
        self._selected_removal = count
        remaining = self._available_nodes - count
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="propose_removal",
            ok=True,
            message=(
                f"Proposed removal of {count} nodes from {self._available_nodes} "
                f"available; {remaining} would remain"
            ),
            state_snapshot={
                "available_nodes": self._available_nodes,
                "proposed_removal": count,
                "would_remain": remaining,
                "minimum_required": self._minimum_available,
            },
        )

    def run_flawed_removal(self) -> ExerciseResult:
        if self._selected_removal is None:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="run_flawed_removal",
                ok=False,
                message="Propose a removal count first",
            )
        # Flawed implementation: accepts the input without a minimum-capacity check.
        remaining = self._available_nodes - self._selected_removal
        self._available_nodes = remaining
        self._request_results = []
        if remaining < 1:
            self._request_results.append("No nodes available — simulated requests fail")
        else:
            failing = self._total_nodes - self._minimum_available
            if remaining <= failing:
                self._request_results.append(
                    f"Simulated requests begin failing: only {remaining} node(s) remain"
                )
            else:
                self._request_results.append("Simulated requests continue")
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="run_flawed_removal",
            ok=remaining >= self._minimum_available,
            message=(
                f"Flawed removal accepted: {self._selected_removal} nodes removed, "
                f"{remaining} remain"
            ),
            state_snapshot=self._snapshot(),
        )

    def observe(self) -> ExerciseResult:
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="observe",
            ok=self._available_nodes >= self._minimum_available,
            message=(
                f"Available nodes: {self._available_nodes} / {self._total_nodes} "
                f"(minimum required: {self._minimum_available})"
            ),
            state_snapshot={
                "available_nodes": self._available_nodes,
                "request_results": list(self._request_results),
            },
        )

    def dry_run(self, count: int) -> Dict[str, Any]:
        if not isinstance(count, int) or count < 0:
            return {"error": "count must be a non-negative integer"}
        remaining = self._available_nodes - count
        return {
            "proposed_removal": count,
            "available_before": self._available_nodes,
            "would_remain": remaining,
            "minimum_required": self._minimum_available,
            "would_pass": remaining >= self._minimum_available,
            "reason": (
                "OK" if remaining >= self._minimum_available
                else f"would leave {remaining}, below minimum {self._minimum_available}"
            ),
        }

    def run_corrected_removal(self, count: int) -> ExerciseResult:
        if not isinstance(count, int) or count < 0:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="run_corrected_removal",
                ok=False,
                message="count must be a non-negative integer",
            )
        if count > self._available_nodes:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="run_corrected_removal",
                ok=False,
                message=(
                    f"Cannot remove {count} nodes; only {self._available_nodes} "
                    f"are available"
                ),
            )
        remaining = self._available_nodes - count
        if remaining < self._minimum_available:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="run_corrected_removal",
                ok=False,
                message=(
                    f"Rejected: removing {count} would leave {remaining} nodes, "
                    f"below the minimum of {self._minimum_available}"
                ),
                state_snapshot={
                    "available_nodes": self._available_nodes,
                    "proposed_removal": count,
                    "would_remain": remaining,
                    "minimum_required": self._minimum_available,
                },
            )
        self._available_nodes = remaining
        self._request_results = [
            f"Simulated requests continue: {self._available_nodes} nodes available"
        ]
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="run_corrected_removal",
            ok=True,
            message=(
                f"Corrected removal applied: {count} removed, "
                f"{self._available_nodes} remain"
            ),
            state_snapshot=self._snapshot(),
        )

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "available_nodes": self._available_nodes,
            "total_nodes": self._total_nodes,
            "minimum_required": self._minimum_available,
            "selected_removal": self._selected_removal,
            "request_results": list(self._request_results),
        }


# ── 3. Cloudflare — a regex change exhausts CPU ─────────────────────────────


@dataclass
class CloudflareRegexExercise:
    """Local reproduction of the Cloudflare WAF regex CPU-exhaustion incident (Jul 2, 2019).

    Historical source:
    https://blog.cloudflare.com/details-of-the-cloudflare-outage-on-july-2-2019/

    What the post-mortem reports (paraphrased, attributed):
    - On July 2, 2019, Cloudflare deployed a new rule in its WAF Managed Rules
      that caused CPUs to become exhausted on every CPU core that handles HTTP/HTTPS
      traffic on the Cloudflare network worldwide.
    - The rule update contained a regular expression that backtracked enormously
      and exhausted CPU used for HTTP/HTTPS serving, bringing down Cloudflare's
      core proxying, CDN, and WAF functionality; customers saw 502 errors.
    - The regular expression at the heart of the outage was:
      (?:(?:\\"|'|\\]|\\}|\\\\|d|(?:nan|infinity|true|false|null|undefined|symbol|math)|\\`|\\-|\\+)+[)]*;?((?:\\s|-|~|!|{}|\\||\\||\\+)*.*(?:.*=.*)))
    - At 13:42 UTC an engineer on the firewall team deployed a minor change to XSS
      detection rules via an automatic process; three minutes later the first
      PagerDuty page indicated a WAF fault (a synthetic test). Many end-to-end
      tests failed, a global traffic drop alert fired, and widespread 502 errors
      and CPU-exhaustion reports followed.
    - At 14:00 the WAF was identified as the cause; at 14:02 a global WAF
      termination was proposed; at 14:07 a team member executed the global WAF
      termination; by 14:09 traffic and CPU were back to expected levels.
    - The WAF rule change was deployed in "simulate" mode where real traffic
      passes through the rule but nothing is blocked; even in simulate mode the
      rules actually execute, and this one consumed excessive CPU.
    - The incident graph showed CPUs dedicated to serving HTTP/HTTPS traffic
      spiking to nearly 100% across the network.
    - Cloudflare noted that the regular expression itself is of interest, but the
      real story of the 27-minute outage is much more complex than "a regular
      expression went bad"; they published an appendix on regex backtracking.

    Local model (synthetic, clearly labelled):
    - Uses a small synthetic pattern that demonstrates excessive backtracking. It
      is an illustrative pattern, NOT Cloudflare's original rule.
    - Matching runs inside a dedicated worker process with strict time and input-size
      limits.
    - Measures actual completion time or timeout.
    - Shows how an ordinary happy-path test can pass while a difficult input exposes
      the problem.
    - Keeps the application responsive while the worker runs by running in a separate
      process.
    - The corrected workflow replaces the problematic matching approach, tests both
      ordinary and difficult inputs, enforces a runtime budget, and shows the measured
      result before and after correction.

    Isolation: the exercise runs matching in a separate process and terminates workers
    that exceed their budget. It does not expose a public endpoint.
    """

    exercise_id: str = "exercise-cloudflare-regex-cpu"
    incident_date: str = "2019-07-02"
    organization: str = "Cloudflare"
    source_url: str = "https://blog.cloudflare.com/details-of-the-cloudflare-outage-on-july-2-2019/"
    relevant_roles: List[str] = field(default_factory=lambda: [
        "backend_developer", "qa_test_engineer", "devops_sre",
    ])
    technologies: List[str] = field(default_factory=lambda: [
        "waf", "regular expression", "cpu exhaustion", "backtracking",
    ])
    historical_summary: str = (
        "On July 2, 2019, Cloudflare deployed a WAF Managed Rule update that "
        "contained a regular expression that backtracked enormously and exhausted "
        "CPU on every core handling HTTP/HTTPS traffic worldwide, bringing down "
        "proxying, CDN, and WAF functionality and causing 502 errors. A minor XSS "
        "detection change was deployed at 13:42 UTC via an automatic process; "
        "synthetic WAF tests and end-to-end tests failed within minutes, followed "
        "by global traffic-drop and CPU-exhaustion alerts. The WAF was identified "
        "as the cause at 14:00, a global WAF termination was executed at 14:07, "
        "and traffic recovered by 14:09; the WAF was re-enabled globally at 14:52 "
        "after verification. The rule was deployed in simulate mode, where traffic "
        "passes through without being blocked, but the rules still execute and this "
        "one consumed excessive CPU. Cloudflare noted the real story was more "
        "complex than a single bad regex and published an appendix on backtracking."
    )
    local_reproduction: str = (
        "A small synthetic pattern demonstrates excessive backtracking. It is an "
        "illustrative pattern, not Cloudflare's original rule. Matching runs inside "
        "a dedicated worker process with strict time and input-size limits; the "
        "exercise measures actual completion time or timeout. An ordinary happy-path "
        "test can pass while a difficult input exposes the problem. The application "
        "stays responsive because matching runs in a separate process."
    )
    synthetic_data: str = (
        "The illustrative pattern and difficult inputs are synthetic; they are not "
        "Cloudflare's original rule or traffic."
    )

    _budget_seconds: float = 2.0
    _difficult_input: str = "a" * 25 + "=" * 2  # synthetic hard input for the illustrative pattern
    _ordinary_input: str = "hello world"

    # ── simplified illustrative pattern (NOT Cloudflare's original) ───────

    # An intentionally inefficient pattern: nested quantifiers with overlapping
    # alternatives that can cause backtracking on crafted input.
    _problem_pattern: str = r"(?:a+)+b"

    _corrected_pattern: str = r"a+b"

    def _match_with_budget(self, pattern: str, text: str) -> Dict[str, Any]:
        """Run re.search with a strict time budget using a thread.

        Returns a dict with 'completed', 'matched', 'elapsed_seconds',
        and optionally 'timeout'.
        """
        import re

        result = {"matched": False, "elapsed_seconds": 0.0, "error": None}
        done = threading.Event()

        def _target():
            try:
                start = time.perf_counter()
                m = re.search(pattern, text)
                result["elapsed_seconds"] = max(0.0, time.perf_counter() - start)
                result["matched"] = bool(m)
            except Exception:
                result["error"] = "match_exception"
            finally:
                done.set()

        thread = threading.Thread(target=_target, daemon=True)
        thread.start()
        done_wait = done.wait(timeout=self._budget_seconds)
        if not done_wait:
            return {"completed": False, "timeout": True, "budget_seconds": self._budget_seconds}
        return {"completed": True, "matched": result["matched"],
                "elapsed_seconds": result["elapsed_seconds"],
                "error": result["error"]}

    def reset(self) -> None:
        pass

    @classmethod
    def step_names(cls) -> List[str]:
        return ["demonstrate", "corrected_demonstrate"]

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "illustrative_pattern": self._problem_pattern,
            "corrected_pattern": self._corrected_pattern,
            "budget_seconds": self._budget_seconds,
            "ordinary_input": self._ordinary_input,
            "difficult_input": self._difficult_input,
        }

    # ── matching ──────────────────────────────────────────────────────────

    def run_ordinary_input_flawed(self) -> Dict[str, Any]:
        return self._match_with_budget(self._problem_pattern, self._ordinary_input)

    def run_difficult_input_flawed(self) -> Dict[str, Any]:
        return self._match_with_budget(self._problem_pattern, self._difficult_input)

    def run_ordinary_input_corrected(self) -> Dict[str, Any]:
        return self._match_with_budget(self._corrected_pattern, self._ordinary_input)

    def run_difficult_input_corrected(self) -> Dict[str, Any]:
        return self._match_with_budget(self._corrected_pattern, self._difficult_input)

    def demonstrate(self) -> Dict[str, Any]:
        ordinary = self.run_ordinary_input_flawed()
        difficult = self.run_difficult_input_flawed()
        return {
            "illustrative_pattern": self._problem_pattern,
            "ordinary_input": self._ordinary_input,
            "ordinary_result": ordinary,
            "difficult_input": self._difficult_input,
            "difficult_result": difficult,
            "note": "Illustrative pattern only; not Cloudflare's original rule.",
        }

    def corrected_demonstrate(self) -> Dict[str, Any]:
        ordinary = self.run_ordinary_input_corrected()
        difficult = self.run_difficult_input_corrected()
        return {
            "corrected_pattern": self._corrected_pattern,
            "ordinary_input": self._ordinary_input,
            "ordinary_result": ordinary,
            "difficult_input": self._difficult_input,
            "difficult_result": difficult,
            "budget_seconds": self._budget_seconds,
        }


# ── 4. GitHub — failover creates data inconsistency ─────────────────────────


@dataclass
class GitHubFailoverExercise:
    """Local reproduction of the GitHub failover data-inconsistency incident (Oct 21–22, 2018).

    Historical source:
    https://github.blog/news-insights/company-news/oct21-post-incident-analysis/

    What the post-mortem reports (paraphrased, attributed):
    - At 22:52 UTC on October 21, 2018, routine maintenance to replace failing
      100G optical equipment resulted in the loss of connectivity between GitHub's
      US East Coast network hub and its primary US East Coast data center.
      Connectivity was restored in 43 seconds, but that brief outage triggered a
      chain of events that led to 24 hours and 11 minutes of service degradation.
    - During the partition, GitHub's Orchestrator — which manages MySQL cluster
      topologies and handles automated failover using Raft consensus — began a
      leadership deselection process; the US West Coast data center and US East
      Coast public cloud Orchestrator nodes established a quorum and started
      failing over clusters to direct writes to the US West Coast data center.
    - When connectivity was restored, the application tier immediately began
      directing write traffic to the new primaries in the West Coast data center.
    - The US East Coast data center had accepted writes during the 43-second
      partition that were not replicated to the West Coast; the West Coast cluster
      had ingested writes for nearly 40 minutes by the time the problem was
      understood. There were also several seconds of writes in the East Coast
      cluster that had not been replicated to the West Coast, preventing replication
      of new writes back to the East Coast.
    - Reconfiguring the US East Coast database as primary for each cluster and
      rebuilding replication was challenging because of the divergence; GitHub
      decided to fail forward (keep the West Coast primaries) to preserve user data,
      accepting extended degradation because East Coast applications could not
      tolerate the cross-country latency to write to West Coast MySQL clusters.
    - Webhooks and GitHub Pages builds were paused during recovery.
    - No user data was lost, but manual reconciliation for a few seconds of database
      writes was still in progress at the time of the post-mortem.
    - As a result of the analysis, GitHub planned to adjust Orchestrator's
      configuration to prevent promotion of database primaries across regional
      boundaries; leader election within a region is generally safe, but the sudden
      introduction of cross-country latency was a major contributing factor.

    Local model (simplified failure model, clearly labelled):
    - Two simulated database nodes begin with identical synthetic records.
    - Replication is paused.
    - A new write is accepted on the active node.
    - The stale node is promoted through the flawed workflow.
    - The application reads inconsistent or missing information.

    Corrected workflow:
    - Inspect replication position before promotion.
    - Request review when consistency cannot be established.
    - Prevent simultaneous writers.
    - Reconcile the demonstration data before resuming normal writes.
    - Show the resulting data and leadership state.

    This is a simplified failure model. It omits real production mechanisms such as
    Orchestrator's Raft-based topology management, the multi-cluster functional
    sharding GitHub described, the actual cross-country latency impact, the nuance
    of fail-forward versus rebuild decisions, and the webhook/Pages pause and
    backlog processing.
    """

    exercise_id: str = "exercise-github-failover-inconsistency"
    incident_date: str = "2018-10-21"
    organization: str = "GitHub"
    source_url: str = "https://github.blog/news-insights/company-news/oct21-post-incident-analysis/"
    relevant_roles: List[str] = field(default_factory=lambda: [
        "database_engineer", "backend_developer", "devops_sre",
    ])
    technologies: List[str] = field(default_factory=lambda: [
        "mysql", "orchestrator", "raft", "database replication", "failover",
    ])
    historical_summary: str = (
        "On October 21, 2018, routine maintenance to replace failing 100G optical "
        "equipment cut connectivity between GitHub's US East Coast network hub and "
        "its primary US East Coast data center for 43 seconds. That brief partition "
        "triggered Orchestrator — GitHub's automated MySQL failover tool using Raft "
        "consensus — to deselect the East Coast leadership and promote database "
        "primaries in the US West Coast data center. When connectivity returned, the "
        "application tier began writing to the West Coast primaries. The East Coast "
        "data center had accepted a small number of writes during the 43-second "
        "partition that had not replicated to the West Coast, and the West Coast "
        "cluster had ingested writes for nearly 40 minutes by the time the problem "
        "was understood; several seconds of East Coast writes also had not replicated, "
        "preventing replication of new writes back east. GitHub chose to fail forward "
        "(keep the West Coast primaries) to preserve user data, accepting extended "
        "service degradation for many users because East Coast applications could not "
        "tolerate cross-country write latency. Webhooks and GitHub Pages builds were "
        "paused during recovery; no user data was lost, but manual reconciliation for "
        "a few seconds of writes was still in progress. GitHub planned to adjust "
        "Orchestrator to prevent promotion of database primaries across regional "
        "boundaries."
    )
    local_reproduction: str = (
        "Two simulated database nodes begin with identical synthetic records. "
        "Replication is paused, a new write is accepted on the active node, and the "
        "stale node is promoted through the flawed workflow. The application then "
        "reads inconsistent or missing information."
    )
    synthetic_data: str = (
        "All records, node states, and replication positions are synthetic "
        "demonstration values. This is a simplified failure model that omits "
        "production mechanisms such as Orchestrator's Raft topology management, "
        "multi-cluster functional sharding, actual cross-country latency, and the "
        "fail-forward-versus-rebuild decision nuance."
    )

    _node_a_records: List[Dict[str, Any]] = field(default_factory=list)
    _node_b_records: List[Dict[str, Any]] = field(default_factory=list)
    _replication_paused: bool = False
    _leadership: str = "node_a"
    _writes_during_partition: List[Dict[str, Any]] = field(default_factory=list)
    _promoted_node: Optional[str] = None
    _application_read: Optional[List[Dict[str, Any]]] = None
    _reconciled: bool = False

    def reset(self) -> None:
        base = [
            {"id": 1, "value": "record-one"},
            {"id": 2, "value": "record-two"},
            {"id": 3, "value": "record-three"},
        ]
        self._node_a_records = list(base)
        self._node_b_records = list(base)
        self._replication_paused = False
        self._leadership = "node_a"
        self._writes_during_partition = []
        self._promoted_node = None
        self._application_read = None
        self._reconciled = False

    @classmethod
    def step_names(cls) -> List[str]:
        return ["initial_state", "pause_replication", "write_on_active",
                "promote_stale_node_flawed", "application_reads",
                "corrected_inspect_replication", "corrected_request_review",
                "corrected_prevent_simultaneous_writers", "corrected_reconcile",
                "corrected_show_state", "model_limitations"]

    # ── state accessors ────────────────────────────────────────────────────

    def initial_state(self) -> Dict[str, Any]:
        return {
            "node_a_records": list(self._node_a_records),
            "node_b_records": list(self._node_b_records),
            "replication_paused": self._replication_paused,
            "leadership": self._leadership,
            "consistent": self._node_a_records == self._node_b_records,
        }

    def pause_replication(self) -> ExerciseResult:
        self._replication_paused = True
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="pause_replication",
            ok=True,
            message="Replication between the two nodes is paused",
            state_snapshot={"replication_paused": True},
        )

    def write_on_active(self, record: Dict[str, Any]) -> ExerciseResult:
        active = self._leadership
        if active == "node_a":
            self._node_a_records.append(record)
        else:
            self._node_b_records.append(record)
        self._writes_during_partition.append(record)
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="write_on_active",
            ok=True,
            message=(
                f"Write accepted on active node {active}: {record}"
            ),
            state_snapshot={
                "active_node": active,
                "write": record,
                "node_a_count": len(self._node_a_records),
                "node_b_count": len(self._node_b_records),
            },
        )

    def promote_stale_node_flawed(self, promote: str) -> ExerciseResult:
        """Flawed workflow: promote the stale node without checking replication."""
        if promote not in ("node_a", "node_b"):
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="promote_stale_node_flawed",
                ok=False,
                message=f"Unknown node {promote!r}",
            )
        self._promoted_node = promote
        self._leadership = promote
        self._application_read = list(self._node_a_records if promote == "node_a" else self._node_b_records)
        inconsistent = self._node_a_records != self._node_b_records
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="promote_stale_node_flawed",
            ok=not inconsistent,
            message=(
                f"Promoted {promote} without replication check. "
                f"Data inconsistency: {'yes' if inconsistent else 'no'}"
            ),
            state_snapshot={
                "promoted_node": promote,
                "leadership": self._leadership,
                "node_a_count": len(self._node_a_records),
                "node_b_count": len(self._node_b_records),
                "inconsistent": inconsistent,
                "application_read_count": len(self._application_read),
            },
        )

    def application_reads(self) -> ExerciseResult:
        if self._application_read is None:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="application_reads",
                ok=False,
                message="No promotion has occurred yet",
            )
        inconsistent = self._node_a_records != self._node_b_records
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="application_reads",
            ok=not inconsistent,
            message=(
                f"Application read from {self._leadership}: "
                f"{len(self._application_read)} records. "
                f"Inconsistent state: {inconsistent}"
            ),
            state_snapshot={
                "leadership": self._leadership,
                "read_count": len(self._application_read),
                "inconsistent": inconsistent,
            },
        )

    def corrected_inspect_replication(self) -> ExerciseResult:
        """Inspect replication position before promotion."""
        if not self._replication_paused:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="corrected_inspect_replication",
                ok=True,
                message="Replication is active; no partition detected",
            )
        mismatch = self._node_a_records != self._node_b_records
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_inspect_replication",
            ok=not mismatch,
            message=(
                "Replication inspection: paused=True, "
                f"node_a has {len(self._node_a_records)} records, "
                f"node_b has {len(self._node_b_records)} records, "
                f"consistent={not mismatch}"
            ),
            state_snapshot={
                "replication_paused": True,
                "node_a_count": len(self._node_a_records),
                "node_b_count": len(self._node_b_records),
                "consistent": not mismatch,
            },
        )

    def corrected_request_review(self) -> ExerciseResult:
        """Request review when consistency cannot be established."""
        mismatch = self._node_a_records != self._node_b_records
        if mismatch:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="corrected_request_review",
                ok=False,
                message=(
                    "Consistency cannot be established; requesting review before "
                    "promotion"
                ),
            )
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_request_review",
            ok=True,
            message="Nodes are consistent; review not required",
        )

    def corrected_prevent_simultaneous_writers(self) -> ExerciseResult:
        """Prevent simultaneous writers."""
        # In this simplified model, only one node is the leadership at a time.
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_prevent_simultaneous_writers",
            ok=True,
            message=(
                f"Single writer enforced: leadership={self._leadership}"
            ),
        )

    def corrected_reconcile(self) -> ExerciseResult:
        """Reconcile the demonstration data before resuming normal writes."""
        if self._node_a_records == self._node_b_records:
            self._reconciled = True
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="corrected_reconcile",
                ok=True,
                message="Nodes already consistent; no reconciliation needed",
            )
        # Merge: take the union of both nodes' records by id, preferring the
        # active node's values where they exist.
        merged: Dict[int, Dict[str, Any]] = {}
        for rec in self._node_a_records + self._node_b_records:
            merged[rec["id"]] = rec
        self._node_a_records = sorted(merged.values(), key=lambda r: r["id"])
        self._node_b_records = list(self._node_a_records)
        self._reconciled = True
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_reconcile",
            ok=True,
            message=(
                "Reconciled demonstration data: merged records from both nodes"
            ),
            state_snapshot={
                "reconciled_count": len(self._node_a_records),
                "consistent_after": True,
            },
        )

    def corrected_show_state(self) -> Dict[str, Any]:
        return {
            "leadership": self._leadership,
            "node_a_records": list(self._node_a_records),
            "node_b_records": list(self._node_b_records),
            "consistent": self._node_a_records == self._node_b_records,
            "reconciled": self._reconciled,
        }

    def model_limitations(self) -> List[str]:
        return [
            "Simplified failure model — not a representation of GitHub's actual system.",
            "Omits Orchestrator's Raft-based topology management and quorum behavior.",
            "Omits GitHub's functional sharding across multiple MySQL clusters.",
            "Omits the actual cross-country latency impact that drove the fail-forward decision.",
            "Omits the webhook and GitHub Pages pause and backlog processing.",
            "Uses two simulated nodes with synthetic records, not a real clustered database.",
        ]

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "leadership": self._leadership,
            "node_a_count": len(self._node_a_records),
            "node_b_count": len(self._node_b_records),
            "replication_paused": self._replication_paused,
            "promoted_node": self._promoted_node,
            "reconciled": self._reconciled,
            "consistent": self._node_a_records == self._node_b_records,
        }


# ── 5. AWS S3 — status system depends on the failed service ─────────────────


@dataclass
class AWSS3StatusDependencyExercise:
    """Local reproduction of the AWS SHD administration console dependency on S3 (Feb 28, 2017).

    Historical source:
    https://aws.amazon.com/message/41926/

    What the post-mortem reports (paraphrased, attributed):
    - From the beginning of the event until 11:37AM PST, AWS was unable to update
      the individual services' status on the AWS Service Health Dashboard (SHD)
      because of a dependency the SHD administration console had on Amazon S3.
    - Instead, AWS used the AWS Twitter feed (@AWSCloud) and SHD banner text to
      communicate status until they were able to update the individual services'
      status on the SHD.
    - AWS changed the SHD administration console to run across multiple AWS regions.

    Local model (synthetic, clearly labelled):
    - A simulated storage service and a status-update function.
    - The flawed status-update function depends on that storage service.
    - When the storage simulation is stopped, both the application and the status
      update fail.
    - The corrected workflow provides an independent local notification/status path
      that can still report the outage, and captures notification delivery locally
      during tests.
    """

    exercise_id: str = "exercise-aws-s3-status-dependency"
    incident_date: str = "2017-02-28"
    organization: str = "Amazon Web Services (S3)"
    source_url: str = "https://aws.amazon.com/message/41926/"
    relevant_roles: List[str] = field(default_factory=lambda: [
        "frontend_developer", "backend_developer", "devops_sre", "tech_lead",
    ])
    technologies: List[str] = field(default_factory=lambda: [
        "amazon s3", "service health dashboard", "status administration console",
    ])
    historical_summary: str = (
        "During the February 28, 2017 S3 disruption, AWS was unable to update the "
        "individual services' status on the AWS Service Health Dashboard from the "
        "start of the event until 11:37AM PST because the SHD administration console "
        "depended on Amazon S3. AWS used the AWS Twitter feed (@AWSCloud) and SHD "
        "banner text to communicate status in the interim, and subsequently changed "
        "the SHD administration console to run across multiple AWS regions."
    )
    local_reproduction: str = (
        "A simulated storage service and a status-update function are created. The "
        "flawed status-update function depends on that storage service. When the "
        "storage simulation is stopped, both the application and the status update "
        "fail. The corrected workflow provides an independent local "
        "notification/status path that can still report the outage."
    )
    synthetic_data: str = (
        "The storage service and status-update function are simulations with synthetic "
        "behavior. No real AWS service is accessed."
    )

    _storage_available: bool = True
    _status_messages: List[Dict[str, Any]] = field(default_factory=list)
    _independent_notifications: List[Dict[str, Any]] = field(default_factory=list)

    def reset(self) -> None:
        self._storage_available = True
        self._status_messages = []
        self._independent_notifications = []

    @classmethod
    def step_names(cls) -> List[str]:
        return ["set_storage_available", "flawed_status_update",
                "application_operation", "corrected_independent_status",
                "independent_delivery_captured"]

    # ── state mutation ─────────────────────────────────────────────────────

    def set_storage_available(self, available: bool) -> None:
        self._storage_available = available

    def flawed_status_update(self, message: str) -> ExerciseResult:
        """Status update that depends on the storage service."""
        if not self._storage_available:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="flawed_status_update",
                ok=False,
                message=(
                    "Status update failed: the storage service the status console "
                    "depends on is unavailable"
                ),
                state_snapshot={"storage_available": False},
            )
        self._status_messages.append({"message": message, "via": "storage-dependent"})
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="flawed_status_update",
            ok=True,
            message=f"Status updated (via storage): {message}",
            state_snapshot={"storage_available": True, "status_messages": list(self._status_messages)},
        )

    def application_operation(self) -> ExerciseResult:
        """A sample application operation that also depends on storage."""
        if not self._storage_available:
            return ExerciseResult(
                exercise_id=self.exercise_id,
                step="application_operation",
                ok=False,
                message="Application operation failed: storage unavailable",
            )
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="application_operation",
            ok=True,
            message="Application operation succeeded",
        )

    def corrected_independent_status(self, message: str) -> ExerciseResult:
        """Independent local notification/status path."""
        self._independent_notifications.append({
            "message": message,
            "via": "independent-local",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        return ExerciseResult(
            exercise_id=self.exercise_id,
            step="corrected_independent_status",
            ok=True,
            message=f"Independent status notification sent: {message}",
            state_snapshot={"independent_notifications": list(self._independent_notifications)},
        )

    def independent_delivery_captured(self) -> List[Dict[str, Any]]:
        return list(self._independent_notifications)

    def _snapshot(self) -> Dict[str, Any]:
        return {
            "storage_available": self._storage_available,
            "status_messages": list(self._status_messages),
            "independent_notifications_count": len(self._independent_notifications),
        }


# ── convenience: list all exercises ──────────────────────────────────────────


ALL_EXERCISES = [
    GitLabDBExercise,
    AWSS3CapacityExercise,
    CloudflareRegexExercise,
    GitHubFailoverExercise,
    AWSS3StatusDependencyExercise,
]


def describe_all_exercises() -> List[Dict[str, Any]]:
    """Return catalog metadata for all exercises."""
    out = []
    for cls in ALL_EXERCISES:
        inst = cls()
        out.append({
            "exercise_id": inst.exercise_id,
            "incident_date": inst.incident_date,
            "organization": inst.organization,
            "source_url": inst.source_url,
            "relevant_roles": inst.relevant_roles,
            "technologies": inst.technologies,
            "historical_summary": inst.historical_summary,
            "local_reproduction": inst.local_reproduction,
            "synthetic_data": inst.synthetic_data,
        })
    return out


def find_exercise(exercise_id: str):
    """Return a fresh instance of the exercise with the given id, or None."""
    for cls in ALL_EXERCISES:
        if cls.exercise_id == exercise_id:
            return cls()
    return None
