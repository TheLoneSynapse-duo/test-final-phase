"""Exercise the HTTP contracts and persistence boundaries missed by direct handler tests."""

import asyncio
import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import settings
from app.guardrails import evaluate, find_rule
from app.models.experience import Experience, ExperienceCreate
from app.routes import experiences, guardrails
from app.services.experience_library import (
    DEMO_EXPERIENCES, ExperienceLibrary, ExperienceStorageError, _sanitize_export,
)

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("integration_guardrail_cli", ROOT / "tools/dejavu_guardrail.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


@pytest.fixture
def client(monkeypatch, tmp_path):
    for field in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_SERVICE_KEY", "SLACK_BOT_TOKEN"):
        monkeypatch.setattr(settings, field, "")
    monkeypatch.setattr(settings, "NOTIFICATION_SECRET", "synthetic-review-secret")
    monkeypatch.setattr(experiences, "_library", ExperienceLibrary())
    monkeypatch.setattr(experiences, "_seed_done", False)
    monkeypatch.setenv("DEJAVU_DRAFT_DIR", str(tmp_path / "drafts"))
    monkeypatch.setenv("DEJAVU_RULE_DIR", str(tmp_path / "rules"))
    app = FastAPI()
    app.include_router(experiences.router)
    app.include_router(guardrails.router)
    with TestClient(app) as http:
        yield http


def test_frontend_urls_seed_and_return_full_details(client):
    listing = client.get("/api/experiences")
    assert listing.status_code == 200
    assert len(listing.json()) == len(DEMO_EXPERIENCES)
    assert len(client.get("/api/experiences").json()) == len(DEMO_EXPERIENCES)
    item = next(item for item in listing.json() if item["mistake_category"] == "database_connections")
    detail = client.get(f"/api/experiences/{item['id']}")
    assert detail.status_code == 200
    assert detail.json()["evidence"]
    assert detail.json()["lessons"]
    assert detail.json()["source"]["author"]
    for path in ("/search?q=pool", "/categories", "/demo", "/exercises", "/relevant?symptoms=pool"):
        assert client.get("/api/experiences" + path).status_code == 200, path
    assert len(client.get("/api/experiences/exercises").json()) == 5


def test_http_export_import_preserves_attribution_and_detects_duplicates(client):
    item = client.get("/api/experiences").json()[0]
    exported = client.post("/api/experiences/export-selected", json={"experience_ids": [item["id"]]}).json()
    assert exported["experience_count"] == 1
    data = exported["experiences"][0]
    data["title"] = "Imported synthetic lesson"
    data["local_practice"] = {"exercise_id": "synthetic-practice", "practice_outcome": "Verified target"}
    preview = client.post("/api/experiences/import/preview", json={"experiences": [data]})
    assert preview.status_code == 200
    assert preview.json()["importable_count"] == 1
    imported = client.post("/api/experiences/import/confirm", json={
        "experiences": preview.json()["experiences"], "importing_user": "synthetic-user",
        "local_notes": "Reviewed during practice",
    })
    assert imported.status_code == 200
    assert imported.json()["imported_count"] == 1
    saved = client.get("/api/experiences/" + imported.json()["imported_ids"][0]).json()
    assert saved["source"]["author"] == data["source"]["author"]
    assert saved["imported_from_id"] == data["id"]
    assert saved["importing_user"] == "synthetic-user"
    assert saved["local_notes"] == "Reviewed during practice"
    assert saved["local_practice"] == data["local_practice"]
    # Importing a lesson must not overwrite its original card.
    assert client.get(f"/api/experiences/{item['id']}").json()["title"] == item["title"]
    repeat = client.post("/api/experiences/import/confirm", json={"experiences": [data]}).json()
    assert repeat["imported_count"] == 0
    assert repeat["duplicate_count"] == 1
    assert client.post("/api/experiences/import/confirm", json={"experiences": [{}]}).status_code == 422


def test_draft_is_saved_readable_versioned_and_cannot_be_adopted_without_allocation(client):
    item = next(item for item in client.get("/api/experiences").json() if item["mistake_category"] == "database_connections")
    url = f"/api/experiences/{item['id']}/draft-rule"
    response = client.post(url, json={"target_service": "checkout-api", "target_namespace": "prod"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ready_for_review"] is False
    rule = result["draft_rule"]
    assert Path(result["draft_path"]).is_file()
    stored = client.get(f"/api/guardrails/rules/{rule['rule_id']}?source=drafts")
    assert stored.status_code == 200
    assert any(issue["code"] == "allocation" for issue in stored.json()["issues"])
    assert client.post("/api/guardrails/rules/adopt", json={"rule": rule, "reviewed_by": ["synthetic-reviewer"]}).status_code == 422
    second = client.post(url, json={}).json()["draft_rule"]
    assert second["version"] == rule["version"] + 1
    # Explicit reviewer evidence completes the draft; no number is invented.
    rule["allocation"] = {"connections": 160, "source": "Synthetic verified reservation", "unit": "connections"}
    adopted = client.post("/api/guardrails/rules/adopt", json={"rule": rule, "reviewed_by": ["synthetic-reviewer"]})
    assert adopted.status_code == 200, adopted.text


def test_experience_draft_extends_the_existing_target_rule_id(client, monkeypatch):
    monkeypatch.setenv("DEJAVU_RULE_DIR", str(ROOT / ".dejavu/rules"))
    item = next(item for item in client.get("/api/experiences").json() if item["mistake_category"] == "database_connections")
    response = client.post(f"/api/experiences/{item['id']}/draft-rule", json={})
    assert response.status_code == 200
    rule = response.json()["draft_rule"]
    assert rule["rule_id"] == "checkout-db-pool-budget"
    assert rule["version"] == 3
    assert rule["incident"]["id"] == item["id"]


@pytest.mark.parametrize("fallback", [False, True])
def test_exports_redact_every_nested_text_field(client, fallback):
    data = copy.deepcopy(DEMO_EXPERIENCES[0])
    synthetic_secret = "SyntheticOnly123"
    data.update(id="synthetic-export", lessons=[f"password={synthetic_secret}"],
                prevention_checklist=[f"password={synthetic_secret}"],
                contributing_configuration=f"password={synthetic_secret}",
                local_notes=f"password={synthetic_secret}",
                local_practice={"notes": [f"password={synthetic_secret}"]})
    exp = Experience(**data)
    if fallback:
        with patch("app.services.privacy_pipeline.PrivacyPipeline", side_effect=RuntimeError("offline")):
            sanitized = _sanitize_export(exp)
    else:
        sanitized = _sanitize_export(exp)
    assert synthetic_secret not in json.dumps(sanitized.model_dump(mode="json"))
    assert sanitized.source.original_url == exp.source.original_url
    assert sanitized.content_fingerprint is None


class Database:
    """A persistent row store shared by distinct application service instances."""
    def __init__(self):
        self.rows = {}

    def table(self, name):
        assert name == "experiences"
        return Query(self)


class Query:
    def __init__(self, database):
        self.database, self.filters, self.payload = database, {}, None

    def select(self, *args): return self
    def limit(self, *args): return self
    def eq(self, key, value):
        self.filters[key] = value
        return self
    def insert(self, payload):
        self.payload = copy.deepcopy(payload)
        return self
    def execute(self):
        if self.payload is not None:
            assert "local_practice" in self.payload
            self.database.rows[self.payload["id"]] = self.payload
        rows = [copy.deepcopy(row) for row in self.database.rows.values()
                if all(row.get(key) == value for key, value in self.filters.items())]
        return SimpleNamespace(data=rows)


def test_practice_round_trips_through_database_across_service_instances():
    async def scenario():
        database = Database()
        first = ExperienceLibrary()
        first._client = database
        create = ExperienceCreate(**{**DEMO_EXPERIENCES[0], "local_practice": {
            "exercise_id": "synthetic-exercise", "practice_outcome": "Restored safely",
        }})
        saved = await first.create_experience(create)
        assert saved.id != create.source.original_url
        second = ExperienceLibrary()
        second._client = database
        restored = await second.get_experience(saved.id)
        assert restored.local_practice == create.local_practice
        assert restored.source == saved.source
        assert not second._in_memory
    asyncio.run(scenario())


def test_configured_database_failure_returns_503_and_never_fakes_save(client, monkeypatch):
    database = MagicMock()
    database.table.side_effect = RuntimeError("database unreachable")
    monkeypatch.setattr(experiences._library, "_client", database)
    monkeypatch.setattr(experiences, "_seed_done", True)
    response = client.post("/api/experiences", json=DEMO_EXPERIENCES[0])
    assert response.status_code == 503
    assert not experiences._library._in_memory


@pytest.mark.parametrize("manifest,state,exit_code", [
    ("unsafe", "blocked", 1), ("fixed", "passed", 0), ("missing", "review_required", 2),
])
def test_cli_results_are_valid_http_notification_payloads(client, monkeypatch, tmp_path, manifest, state, exit_code):
    # Use the actual CLI output and actual receiving HTTP endpoint.
    monkeypatch.delenv("DEJAVU_RULE_DIR")
    head = ROOT
    args = ["check", "--rules", str(ROOT / ".dejavu/rules"), "--rule", "checkout-db-pool-budget"]
    if manifest == "missing":
        head = tmp_path / "empty-head"
        head.mkdir()
    else:
        args += ["--path", f"demo/checkout-api/{manifest}/deployment.yaml"]
    result_path = tmp_path / "check-result.json"
    assert cli.main(args + ["--head", str(head), "--result-file", str(result_path)]) == exit_code
    result = json.loads(result_path.read_text())
    assert result["check_state"] == state
    if manifest == "unsafe":
        assert result["suggested_math"] == "9"
        assert result["offending_file"].endswith("unsafe/deployment.yaml")
    result.update(service="checkout-api", environment="prod", commit_sha="a" * 40,
                  rule_id="checkout-db-pool-budget", rule_version=2)
    response = client.post("/api/guardrails/notifications/ingest", json=result,
                           headers={"X-Notification-Secret": "synthetic-review-secret"})
    assert response.status_code == 200, response.text


def test_notifier_uses_pr_head_and_reports_missing_result_without_demo(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_HEAD_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    monkeypatch.setenv("GITHUB_PULL_REQUEST_NUMBER", "42")
    response = MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = b'{"accepted":true}'
    with patch("urllib.request.urlopen", return_value=response) as post:
        result = cli.main(["notify", "--github", "--rules", str(ROOT / ".dejavu/rules"),
                           "--app-url", "https://example.invalid", "--secret", "synthetic-secret",
                           "--result-file", str(tmp_path / "missing.json")])
    assert result == 0
    payload = json.loads(post.call_args.args[0].data)
    assert payload["check_state"] == "unavailable"
    assert payload["commit_sha"] == "a" * 40
    assert payload["pull_request"] == "42"
    assert payload["calculation"] is None
    assert "synthetic-secret" not in json.dumps(payload)


def test_exercise_dispatch_rejects_internal_methods(client):
    response = client.post("/api/experiences/exercises/exercise-gitlab-wrong-db-target/step",
                           json={"step": "__getattribute__", "params": {"name": "_primary_records"}})
    assert response.status_code == 400
