"""installation_token against githubkit's real response model, with the GitHub calls replaced."""
from types import SimpleNamespace as NS

from githubkit.versions.latest.models import InstallationToken

import github_app


def test_token_is_returned_and_cached_with_githubkits_expiry_type(monkeypatch):
    minted = []

    def create(installation_id, data):
        minted.append((installation_id, data))
        return NS(parsed_data=InstallationToken(token="app-token", expires_at="2099-01-01T00:00:00Z"))

    fake = NS(rest=NS(apps=NS(create_installation_access_token=create)))
    monkeypatch.setattr(github_app, "GitHub", lambda auth: fake)
    monkeypatch.setattr(github_app, "AppAuthStrategy", lambda *args: None)
    monkeypatch.setattr(github_app, "_app_credentials", lambda: ("1", "key"))
    monkeypatch.setattr(github_app, "_installation_id", lambda repo: 42)
    monkeypatch.setattr(github_app, "_tokens", {})

    for _ in range(2):
        assert github_app.installation_token("owner/repo", {"contents": "write"}) == "app-token"
    assert minted == [(42, {"repositories": ["repo"], "permissions": {"contents": "write"}})]
