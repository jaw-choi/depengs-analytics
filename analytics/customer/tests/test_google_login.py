import json
import sys
from unittest.mock import Mock

import pytest

from analytics.customer import google_login, forms_io
from analytics.customer.forms_io import FormsError, SCOPES


CLIENT_ID = "123-test.apps.googleusercontent.com"
FAKE_SECRET = "synthetic-client-secret"


def credentials(refresh="synthetic-refresh-token", granted=None):
    result = Mock()
    result.refresh_token = refresh
    result.granted_scopes = granted
    result.to_json.return_value = json.dumps({
        "client_id": CLIENT_ID, "client_secret": FAKE_SECRET,
        "refresh_token": refresh, "token_uri": "https://oauth2.googleapis.com/token",
    })
    return result


def test_client_config_no_file_required():
    config = google_login.client_config(CLIENT_ID, FAKE_SECRET)
    assert config["installed"]["client_id"] == CLIENT_ID
    assert config["installed"]["token_uri"] == "https://oauth2.googleapis.com/token"
    assert config["installed"]["redirect_uris"] == ["http://localhost"]


@pytest.mark.parametrize("client,secret", [("bad", FAKE_SECRET), (CLIENT_ID, ""), (CLIENT_ID, "bad secret")])
def test_invalid_input_not_echoed(client, secret):
    with pytest.raises(FormsError) as caught:
        google_login.client_config(client, secret)
    assert FAKE_SECRET not in str(caught.value)


def test_saved_token_is_google_auth_compatible(tmp_path):
    from google.oauth2.credentials import Credentials
    path = google_login.save_token(credentials(), tmp_path / "google/token.json")
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["type"] == "authorized_user"
    assert payload["scopes"] == list(SCOPES)
    loaded = Credentials.from_authorized_user_file(str(path), scopes=SCOPES)
    assert loaded.refresh_token == "synthetic-refresh-token"


@pytest.mark.parametrize("creds", [credentials(refresh=None), credentials(granted=[SCOPES[0]])])
def test_failed_login_preserves_existing_token(tmp_path, creds):
    path = tmp_path / "token.json"
    path.write_text("existing", encoding="utf-8")
    with pytest.raises(FormsError):
        google_login.save_token(creds, path)
    assert path.read_text(encoding="utf-8") == "existing"


def test_noninteractive_input_refused(monkeypatch):
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: False))
    factory = Mock()
    with pytest.raises(FormsError, match="interactive"):
        google_login.login(flow_factory=factory)
    factory.assert_not_called()


def prepare_interactive(monkeypatch):
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.setattr(sys, "stderr", Mock(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda prompt: CLIENT_ID)
    monkeypatch.setattr(google_login, "getpass", lambda prompt: FAKE_SECRET)


def test_login_uses_pkce_loopback_and_hidden_secret(monkeypatch, tmp_path, capsys):
    prepare_interactive(monkeypatch)
    monkeypatch.setattr(google_login, "default_token_path", lambda: tmp_path / "token.json")
    flow = Mock()
    flow.run_local_server.return_value = credentials(granted=list(SCOPES))
    factory = Mock(return_value=flow)
    assert google_login.login(flow_factory=factory).exists()
    assert factory.call_args.kwargs["autogenerate_code_verifier"] is True
    assert factory.call_args.kwargs["scopes"] == list(SCOPES)
    assert flow.run_local_server.call_args.kwargs["host"] == "127.0.0.1"
    assert flow.run_local_server.call_args.kwargs["bind_addr"] == "127.0.0.1"
    assert flow.run_local_server.call_args.kwargs["timeout_seconds"] == 300
    assert FAKE_SECRET not in capsys.readouterr().out


def test_provider_error_details_not_exposed(monkeypatch):
    prepare_interactive(monkeypatch)
    flow = Mock()
    flow.run_local_server.side_effect = RuntimeError(FAKE_SECRET)
    with pytest.raises(FormsError) as caught:
        google_login.login(flow_factory=Mock(return_value=flow))
    assert FAKE_SECRET not in str(caught.value)


def test_local_token_auto_discovery(monkeypatch, tmp_path):
    path = google_login.save_token(credentials(), tmp_path / "token.json")
    monkeypatch.delenv("GGD_GOOGLE_CREDENTIALS", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.setattr(google_login, "default_token_path", lambda: path)
    session = forms_io.authorized_transport()
    assert session.credentials.client_id == CLIENT_ID


def test_explicit_credentials_path_takes_priority(monkeypatch, tmp_path):
    path = google_login.save_token(credentials(), tmp_path / "explicit.json")
    monkeypatch.setenv("GGD_GOOGLE_CREDENTIALS", str(tmp_path / "missing.json"))
    session = forms_io.authorized_transport(path)
    assert session.credentials.client_id == CLIENT_ID


def test_client_settings_are_not_accepted_as_token(tmp_path):
    path = tmp_path / "client.json"
    path.write_text(json.dumps(google_login.client_config(CLIENT_ID, FAKE_SECRET)), encoding="utf-8")
    with pytest.raises(FormsError, match="login-google"):
        forms_io.authorized_transport(path)
