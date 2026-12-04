"""The capacity model: planned pods × connections per pod against an allocation.

Only the supported class is modelled, and every assumption is stated in the
verdict rather than hidden:

* peak pod count during a rolling update = replicas + maxSurge (default 25%,
  rounded up, exactly as Kubernetes rounds an intstr percentage),
* `Recreate` has no surge,
* each pod's demand is the container's `DB_POOL_SIZE`-style env value,
* the budget is the allocation reserved for this service, never the database's
  global `max_connections`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional

from .manifest import ContainerConfig, DeploymentDocument, EnvValue

DEFAULT_MAX_SURGE_PERCENT = 25
DEFAULT_POOL_ENV_VAR = "DB_POOL_SIZE"

ASSUMPTIONS: List[str] = [
    "Peak pod count = spec.replicas + maxSurge (Kubernetes default maxSurge 25%, rounded up).",
    "Each planned pod opens the container's configured pool size; pool overflow and pgbouncer-style "
    "pooling are not modelled and must be covered by a separate rule.",
    "The budget is the allocation reserved for this service, not the database's global max_connections.",
    "Horizontal pod autoscalers are not modelled: a Deployment that relies on one must be reviewed.",
    "Old-revision pods are assumed to be replaced one-for-one during the rollout; they are draining, "
    "not part of the new revision's demand.",
]


class ReviewRequired(Exception):
    """Raised when a required input cannot be established."""

    def __init__(self, code: str, message: str, path: Optional[str] = None, line: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path
        self.line = line

    def as_issue(self) -> dict:
        issue = {"code": self.code, "message": self.message}
        if self.path:
            issue["path"] = self.path
        if self.line:
            issue["line"] = self.line
        return issue


def resolve_surge(document: DeploymentDocument, replicas: int) -> tuple[int, str]:
    """Peak extra pods from the rollout strategy, as Kubernetes would compute it."""
    if document.strategy == "Recreate":
        return 0, "strategy Recreate: no surge pods (old pods stop before new ones start)"

    if document.strategy != "RollingUpdate":
        raise ReviewRequired(
            "unsupported-strategy",
            f"spec.strategy.type is {document.strategy!r}; only RollingUpdate and Recreate are modelled",
            path=document.path,
        )

    raw = document.max_surge_raw
    if raw is None:
        surge = math.ceil(replicas * DEFAULT_MAX_SURGE_PERCENT / 100)
        return surge, (
            f"maxSurge not declared: Kubernetes default {DEFAULT_MAX_SURGE_PERCENT}% "
            f"of {replicas} replicas, rounded up = {surge}"
        )

    text = raw.strip()
    if text.endswith("%"):
        try:
            percent = int(text[:-1])
        except ValueError:
            raise ReviewRequired(
                "invalid-max-surge",
                f"maxSurge {raw!r} is not a valid percentage",
                path=document.path,
                line=document.max_surge_line,
            )
        if percent < 0:
            raise ReviewRequired(
                "invalid-max-surge", f"maxSurge {raw!r} cannot be negative", path=document.path
            )
        surge = math.ceil(replicas * percent / 100)
        return surge, f"maxSurge {percent}% of {replicas} replicas, rounded up = {surge}"

    try:
        surge = int(text)
    except ValueError:
        raise ReviewRequired(
            "invalid-max-surge",
            f"maxSurge {raw!r} is neither an integer nor a percentage",
            path=document.path,
            line=document.max_surge_line,
        )
    if surge < 0:
        raise ReviewRequired("invalid-max-surge", f"maxSurge {raw!r} cannot be negative", path=document.path)
    return surge, f"maxSurge {surge} pods"


def pool_setting(document: DeploymentDocument, container: ContainerConfig, env_var: str) -> EnvValue:
    """The connections-per-pod value, or an explicit reason it is unavailable."""
    entry = container.env.get(env_var)
    if entry is None:
        raise ReviewRequired(
            "missing-pool-setting",
            f"container {container.name!r} does not declare {env_var}; the guardrail will not guess a pool size",
            path=document.path,
        )
    if entry.source == "valueFrom":
        raise ReviewRequired(
            "referenced-pool-setting",
            f"{env_var} comes from valueFrom (ConfigMap/Secret); render or inline the value before checking",
            path=document.path,
            line=entry.line_number,
        )
    if entry.value is None or entry.value.strip() == "":
        raise ReviewRequired(
            "empty-pool-setting",
            f"{env_var} is declared without a value",
            path=document.path,
            line=entry.line_number,
        )
    try:
        value = int(entry.value.strip())
    except ValueError:
        raise ReviewRequired(
            "non-numeric-pool-setting",
            f"{env_var} is {entry.value!r}, which is not an integer connection count",
            path=document.path,
            line=entry.line_number,
        )
    if value <= 0:
        raise ReviewRequired(
            "non-positive-pool-setting",
            f"{env_var} is {value}; a pool size must be a positive integer",
            path=document.path,
            line=entry.line_number,
        )
    return entry


@dataclass
class Plan:
    replicas: int
    surge: int
    surge_reason: str
    planned_pods: int
    connections_per_pod: int
    pool_env: EnvValue


def plan(document: DeploymentDocument, container: ContainerConfig, env_var: str) -> Plan:
    if document.replicas is None:
        raise ReviewRequired(
            "missing-replicas",
            "spec.replicas is not declared, so the planned pod count is ambiguous "
            "(Kubernetes defaults to 1, but an autoscaler may own the count)",
            path=document.path,
            line=document.metadata_name_line,
        )
    if document.replicas < 0:
        raise ReviewRequired("invalid-replicas", "spec.replicas cannot be negative", path=document.path)

    surge, reason = resolve_surge(document, document.replicas)
    pool = pool_setting(document, container, env_var)
    return Plan(
        replicas=document.replicas,
        surge=surge,
        surge_reason=reason,
        planned_pods=document.replicas + surge,
        connections_per_pod=int(pool.value),
        pool_env=pool,
    )


def math_sentence(pods: int, per_pod: int, allocation: int) -> tuple[int, str, int]:
    required = pods * per_pod
    headroom = allocation - required
    if required <= allocation:
        return required, f"{pods} × {per_pod} = {required} <= {allocation}, passes with {headroom} spare", headroom
    return required, f"{pods} × {per_pod} = {required} > {allocation}, over by {-headroom}", headroom


def suggest_pool_size(planned_pods: int, allocation: int) -> Optional[int]:
    if planned_pods <= 0:
        return None
    return allocation // planned_pods
