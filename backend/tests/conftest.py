"""Repository tests never use developer credentials or send external messages."""

import os
import socket

import pytest

# Clear integration configuration before application modules are collected.
for name in (
    "SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_SERVICE_KEY", "GEMINI_API_KEY",
    "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_SIGNING_SECRET", "LOBSTER_TRAP_BASE_URL",
):
    os.environ[name] = ""


@pytest.fixture(autouse=True)
def offline_integrations(monkeypatch):
    def blocked(*args, **kwargs):
        raise RuntimeError("External networking is disabled in repository tests")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    from slack_sdk import WebClient
    monkeypatch.setattr(WebClient, "api_call", blocked)
