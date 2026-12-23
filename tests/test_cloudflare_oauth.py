from __future__ import annotations

from urllib.error import URLError

import pytest
from cryptography.fernet import Fernet

from public_health_framework.cloudflare import CloudflareOAuth


def test_cloudflare_oauth_authorizes_encrypts_and_selects_account(tmp_path, monkeypatch):
    monkeypatch.setenv("PHFRAME_CLOUDFLARE_CLIENT_ID", "client-id")
    monkeypatch.setenv("PHFRAME_CLOUDFLARE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("PHFRAME_CREDENTIAL_KEY", Fernet.generate_key().decode())
    oauth = CloudflareOAuth(tmp_path)
    url = oauth.begin("https://health.example/api/integrations/cloudflare/callback")
    assert url.startswith("https://dash.cloudflare.com/oauth2/auth?")
    assert "code_challenge=" in url
    pending = oauth._load(oauth.state_path)

    def request(url, form=None, bearer=""):
        if url == oauth.token_url:
            return {"access_token": "secret-access", "refresh_token": "secret-refresh", "expires_in": 3600}
        return {"success": True, "result": [{"id": "account-a", "name": "Health A"}, {"id": "account-b", "name": "Health B"}]}

    monkeypatch.setattr(oauth, "_request_json", request)
    result = oauth.complete("authorization-code", pending["state"])
    assert result["connected"] is True
    assert result["account"]["id"] == "account-a"
    assert b"secret-access" not in oauth.credentials_path.read_bytes()
    assert oauth.select_account("account-b")["account"]["name"] == "Health B"
    assert oauth.deployment_credentials() == ("account-b", "secret-access")
    oauth.disconnect()
    assert oauth.status()["connected"] is False


def test_cloudflare_oauth_rejects_invalid_state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHFRAME_CLOUDFLARE_CLIENT_ID", "client-id")
    monkeypatch.setenv("PHFRAME_CLOUDFLARE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("PHFRAME_CREDENTIAL_KEY", Fernet.generate_key().decode())
    oauth = CloudflareOAuth(tmp_path)
    oauth.begin("https://health.example/callback")
    try:
        oauth.complete("code", "wrong-state")
    except ValueError as error:
        assert "state" in str(error)
    else:
        raise AssertionError("Invalid OAuth state was accepted")


def test_hosted_broker_flow_requires_no_local_client_secret(tmp_path, monkeypatch):
    monkeypatch.delenv("PHFRAME_CLOUDFLARE_CLIENT_ID", raising=False)
    monkeypatch.delenv("PHFRAME_CLOUDFLARE_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("PHFRAME_CREDENTIAL_KEY", Fernet.generate_key().decode())
    oauth = CloudflareOAuth(tmp_path)
    monkeypatch.setattr(oauth, "_probe_broker", lambda: None)
    url = oauth.begin("http://127.0.0.1:8000/api/integrations/cloudflare/callback")
    assert url.startswith(oauth.default_broker_url + "/oauth/authorize?")
    assert "broker%2Fcallback" in url
    pending = oauth._load(oauth.state_path)
    monkeypatch.setattr(oauth, "_request_json", lambda *args, **kwargs: {"data": {"token": {"access_token": "broker-access", "refresh_token": "broker-refresh", "expires_in": 3600}, "accounts": [{"id": "account-a", "name": "Health"}]}})
    assert oauth.complete_broker("single-use-code", pending["state"])["connected"] is True


def test_hosted_broker_unreachable_fails_clearly_instead_of_redirecting(tmp_path, monkeypatch):
    monkeypatch.delenv("PHFRAME_CLOUDFLARE_CLIENT_ID", raising=False)
    monkeypatch.delenv("PHFRAME_CLOUDFLARE_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("PHFRAME_CREDENTIAL_KEY", Fernet.generate_key().decode())
    oauth = CloudflareOAuth(tmp_path)

    def unreachable(request, timeout=4):
        raise URLError("[Errno 8] nodename nor servname provided, or not known")

    monkeypatch.setattr("public_health_framework.cloudflare.urlopen", unreachable)
    with pytest.raises(ValueError, match="unreachable"):
        oauth.begin("http://127.0.0.1:8000/api/integrations/cloudflare/callback")


def test_pages_project_is_reused_or_created_through_api(tmp_path, monkeypatch):
    oauth = CloudflareOAuth(tmp_path)
    calls = []

    def request(url, form=None, bearer="", json_body=None):
        calls.append((url, bearer, json_body))
        if json_body is None:
            return {"success": True, "result": []}
        return {"success": True, "result": {"name": json_body["name"], "subdomain": f"{json_body['name']}.pages.dev"}}

    monkeypatch.setattr(oauth, "_request_json", request)
    project = oauth.ensure_pages_project("account-a", "oauth-access", "health-dashboard")
    assert project["subdomain"] == "health-dashboard.pages.dev"
    assert calls[-1][2] == {"name": "health-dashboard", "production_branch": "main"}

    monkeypatch.setattr(oauth, "_request_json", lambda *args, **kwargs: {"success": True, "result": [project]})
    assert oauth.ensure_pages_project("account-a", "oauth-access", "health-dashboard") == project
