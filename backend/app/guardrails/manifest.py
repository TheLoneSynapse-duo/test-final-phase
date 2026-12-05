"""Structured reading of the one manifest format the guardrail supports.

Supported input: a plain Kubernetes `apps/v1` Deployment for a single service.
Helm charts are *not* parsed here — an unrendered template is reported as
REVIEW REQUIRED so a human renders the chart rather than the checker guessing
at Go template syntax.

The parser is deliberately strict. Anything it cannot establish (a referenced
env value, duplicate keys, a missing replica count, an unsupported strategy) is
returned as an `issue` and the caller must translate that into NEEDS_REVIEW.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import yaml

SUPPORTED_API_VERSION = "apps/v1"
SUPPORTED_KIND = "Deployment"
SUPPORTED_HPA_KIND = "HorizontalPodAutoscaler"
HELM_MARKERS = ("{{", "{%")

# A `- name: X` entry in an env list, and the fields that may follow it.
_ENV_NAME_RE = re.compile(r"^\s*-\s*name:\s*[\"']?([A-Za-z_][\w.-]*)[\"']?\s*$")
_ENV_VALUE_RE = re.compile(r"^\s*value:\s*(.*)$")
_CONTAINER_NAME_RE = re.compile(r"^\s*-\s*name:\s*[\"']?([A-Za-z0-9][\w.-]*)[\"']?\s*$")


class ManifestError(Exception):
    """A problem that stops the manifest being read at all."""

    def __init__(self, message: str, line: Optional[int] = None):
        super().__init__(message)
        self.line = line


class DuplicateKeyError(ManifestError):
    pass


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses to silently overwrite a repeated mapping key."""


def _construct_mapping(loader: yaml.SafeLoader, node: yaml.Node, deep: bool = False) -> Dict:
    mapping: Dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise DuplicateKeyError(
                f"duplicate key '{key}' at line {key_node.start_mark.line + 1}",
                line=key_node.start_mark.line + 1,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


@dataclass
class EnvValue:
    """One env entry, with the line it was declared on."""

    name: str
    value: Optional[str]
    source: str  # "value" | "valueFrom" | "unset"
    line_number: int
    line_text: str

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "value": self.value,
            "source": self.source,
            "line_number": self.line_number,
            "line_text": self.line_text,
        }


@dataclass
class ContainerConfig:
    name: str
    env: Dict[str, EnvValue] = field(default_factory=dict)
    duplicate_env: List[str] = field(default_factory=list)


@dataclass
class HpaDocument:
    """A HorizontalPodAutoscaler that may own the target Deployment's replica count."""

    path: str
    name: str
    namespace: Optional[str]
    target_kind: str
    target_name: str
    target_namespace: Optional[str]
    min_replicas: Optional[int]
    max_replicas: Optional[int]


@dataclass
class DeploymentDocument:
    path: str
    text: str
    api_version: str
    kind: str
    name: str
    namespace: Optional[str]
    replicas: Optional[int]
    replicas_line: Optional[int]
    strategy: str
    max_surge_raw: Optional[str]
    max_surge_line: Optional[int]
    containers: List[ContainerConfig] = field(default_factory=list)
    metadata_name_line: Optional[int] = None

    def container(self, name: str) -> Optional[ContainerConfig]:
        for container in self.containers:
            if container.name == name:
                return container
        return None

    def container_names(self) -> List[str]:
        return [c.name for c in self.containers]

    def summary(self) -> dict:
        return {
            "path": self.path,
            "namespace": self.namespace,
            "deployment": self.name,
            "replicas": self.replicas,
            "strategy": self.strategy,
            "max_surge": self.max_surge_raw,
            "containers": self.container_names(),
        }


def _line_of(lines: List[str], pattern: re.Pattern, start: int = 0) -> Optional[int]:
    for index in range(start, len(lines)):
        if pattern.search(lines[index]):
            return index + 1
    return None


def _env_entries(lines: List[str], container: str, container_env: List[dict]) -> Tuple[Dict[str, EnvValue], List[str]]:
    """Attach declaration lines to the parsed env list.

    Line attribution is textual on purpose: the YAML loader gives no positions,
    and the annotator needs the exact `value:` line to point a PR reviewer at.
    Entries are matched in declaration order, which is what a manifest has.
    """
    env: Dict[str, EnvValue] = {}
    duplicates: List[str] = []

    # Only look at the container's own text block: from its `- name:` line to
    # the next sibling container or the end of the file.
    start = None
    for index, line in enumerate(lines):
        match = _CONTAINER_NAME_RE.match(line)
        if match and match.group(1) == container:
            start = index
            break
    if start is None:
        start = 0

    end = len(lines)
    container_indent = len(lines[start]) - len(lines[start].lstrip())
    for index in range(start + 1, len(lines)):
        if not _CONTAINER_NAME_RE.match(lines[index]):
            continue
        # A sibling container sits at the same indentation as this list item;
        # env entries are indented deeper and must stay inside the block.
        if len(lines[index]) - len(lines[index].lstrip()) == container_indent:
            end = index
            break

    block = lines[start:end]
    offset = start
    cursor = 0
    seen: Dict[str, int] = {}

    for entry in container_env or []:
        if not isinstance(entry, dict) or "name" not in entry:
            continue
        env_name = str(entry["name"])
        name_line = None
        while cursor < len(block):
            match = _ENV_NAME_RE.match(block[cursor])
            cursor += 1
            if match and match.group(1) == env_name:
                name_line = cursor  # 1-based within block == index+1 after increment
                break

        if name_line is None:
            env_line_index = 0
            env_line_text = ""
        else:
            env_line_index = name_line
            env_line_text = block[name_line - 1].strip()

        value_line = None
        if name_line is not None:
            for look in range(name_line, min(name_line + 6, len(block))):
                if _ENV_VALUE_RE.match(block[look]):
                    value_line = look + 1
                    break

        if "valueFrom" in entry:
            source = "valueFrom"
            value = None
        elif "value" in entry and entry["value"] is not None:
            source = "value"
            value = str(entry["value"])
        else:
            source = "unset"
            value = None

        if env_name in seen:
            duplicates.append(env_name)
            continue
        seen[env_name] = 1

        absolute_name_line = (offset + env_line_index) if env_line_index else 0
        absolute_value_line = (offset + value_line) if value_line else None
        env[env_name] = EnvValue(
            name=env_name,
            value=value,
            source=source,
            line_number=absolute_value_line or absolute_name_line,
            line_text=(
                lines[absolute_value_line - 1].strip()
                if absolute_value_line and absolute_value_line <= len(lines)
                else env_line_text
            ),
        )

    return env, duplicates


def parse_documents(path: str, text: str) -> Tuple[List[DeploymentDocument], List[dict]]:
    """Deployments only (kept for callers that do not care about autoscalers)."""
    deployments, _hpas, issues = parse_resources(path, text)
    return deployments, issues


def parse_resources(
    path: str, text: str
) -> Tuple[List[DeploymentDocument], List[HpaDocument], List[dict]]:
    """Parse one YAML file into Deployments, HPAs and non-fatal issues."""
    issues: List[dict] = []
    deployments: List[DeploymentDocument] = []
    hpas: List[HpaDocument] = []
    lines = text.splitlines()

    if "{{" in text or "{%" in text:
        raise ManifestError(
            "unrendered Helm template (found Go template markers); render the chart "
            "with `helm template` and evaluate the resulting Deployment",
            line=_line_of(lines, re.compile(r"\{\{|\{%")),
        )

    try:
        documents = list(yaml.load_all(text, Loader=_StrictLoader))
    except DuplicateKeyError as exc:
        raise DuplicateKeyError(str(exc), line=exc.line) from exc
    except yaml.YAMLError as exc:
        raise ManifestError(f"YAML could not be parsed: {exc}", line=None) from exc

    for document in documents:
        if not isinstance(document, dict):
            continue
        kind = document.get("kind")
        if kind is None:
            issues.append({
                "code": "missing-kind",
                "message": f"{path} has no `kind`; it is not a Kubernetes resource",
            })
            continue
        if kind == SUPPORTED_HPA_KIND:
            hpa = _parse_hpa(path, document)
            if isinstance(hpa, dict):
                issues.append(hpa)
            elif hpa is not None:
                hpas.append(hpa)
            continue
        if kind != SUPPORTED_KIND:
            issues.append({
                "code": "unsupported-kind",
                "message": f"{path} declares kind {kind}; the guardrail only evaluates Deployments "
                           "and needs HorizontalPodAutoscalers to be visible",
            })
            continue

        api_version = str(document.get("apiVersion", ""))
        if api_version != SUPPORTED_API_VERSION:
            issues.append({
                "code": "unsupported-api-version",
                "message": f"{path} uses apiVersion {api_version or '(none)'}; supported: {SUPPORTED_API_VERSION}",
            })

        metadata = document.get("metadata") or {}
        spec = document.get("spec") or {}
        if not isinstance(metadata, dict) or not isinstance(spec, dict):
            issues.append({"code": "invalid-shape", "message": f"{path} has an unreadable metadata/spec block"})
            continue

        name = str(metadata.get("name") or "")
        namespace = metadata.get("namespace")
        namespace = str(namespace) if namespace else None
        if not name:
            issues.append({"code": "missing-name", "message": f"{path} has no metadata.name"})

        replicas = spec.get("replicas")
        replicas_line = _line_of(lines, re.compile(r"^\s*replicas:\s*\d+\s*$"))
        strategy_block = spec.get("strategy") or {}
        strategy = str((strategy_block or {}).get("type") or "RollingUpdate")
        rolling = (strategy_block or {}).get("rollingUpdate") or {}
        max_surge_raw = rolling.get("maxSurge")
        max_surge_raw = str(max_surge_raw) if max_surge_raw is not None else None
        max_surge_line = _line_of(lines, re.compile(r"^\s*maxSurge:\s*\S+\s*$"))

        containers: List[ContainerConfig] = []
        pod_spec = spec.get("template", {}).get("spec", {}) if isinstance(spec.get("template"), dict) else {}
        for container in (pod_spec or {}).get("containers") or []:
            if not isinstance(container, dict):
                continue
            env_list = container.get("env") or []
            env, duplicate_env = _env_entries(lines, str(container.get("name") or ""), env_list)
            containers.append(ContainerConfig(
                name=str(container.get("name") or ""),
                env=env,
                duplicate_env=duplicate_env,
            ))

        deployments.append(DeploymentDocument(
            path=path,
            text=text,
            api_version=api_version,
            kind=kind,
            name=name,
            namespace=namespace,
            replicas=int(replicas) if isinstance(replicas, int) else None,
            replicas_line=replicas_line,
            strategy=strategy,
            max_surge_raw=max_surge_raw,
            max_surge_line=max_surge_line,
            containers=containers,
        ))

    return deployments, hpas, issues


def _parse_hpa(path: str, document: dict):
    """Read the scale target of an HPA; unreadable HPAs become an issue, not a crash."""
    metadata = document.get("metadata") or {}
    spec = document.get("spec") or {}
    if not isinstance(metadata, dict) or not isinstance(spec, dict):
        return {"code": "invalid-hpa", "message": f"{path} has an unreadable HPA metadata/spec block"}

    api_version = str(document.get("apiVersion") or "")
    if not api_version.startswith("autoscaling/"):
        return {
            "code": "invalid-hpa",
            "message": f"{path} declares kind HorizontalPodAutoscaler with apiVersion {api_version or '(none)'}",
        }

    target = spec.get("scaleTargetRef") or {}
    if not isinstance(target, dict) or not target.get("name"):
        return {
            "code": "invalid-hpa",
            "message": f"{path} HPA has no spec.scaleTargetRef.name, so it cannot be tied to a Deployment",
        }

    namespace = metadata.get("namespace")
    target_namespace = target.get("namespace")

    return HpaDocument(
        path=path,
        name=str(metadata.get("name") or ""),
        namespace=str(namespace) if namespace else None,
        target_kind=str(target.get("kind") or "Deployment"),
        target_name=str(target.get("name")),
        target_namespace=str(target_namespace) if target_namespace else None,
        min_replicas=spec.get("minReplicas") if isinstance(spec.get("minReplicas"), int) else None,
        max_replicas=spec.get("maxReplicas") if isinstance(spec.get("maxReplicas"), int) else None,
    )


def looks_like_helm_chart(path: str, text: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name in ("Chart.yaml", "Chart.yml") or any(marker in text for marker in HELM_MARKERS)
