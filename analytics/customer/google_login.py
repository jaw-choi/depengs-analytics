"""Interactive desktop OAuth without downloading a client configuration file."""
from __future__ import annotations

from getpass import getpass
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from .forms_io import FormsError, SCOPES


def default_token_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "DepengsGamePulse/google/forms_token.json"


def client_config(client_id: str, client_secret: str) -> dict:
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", client_id):
        raise FormsError("Invalid desktop OAuth client ID (expected ...apps.googleusercontent.com)")
    if not client_secret or any(c.isspace() for c in client_secret):
        raise FormsError("Client secret must be nonempty with no whitespace")
    return {"installed": {
        "client_id": client_id,
        "client_secret": client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }}


def save_token(credentials, destination: Path) -> Path:
    """Only serialize after successful consent; preserve any previous token on failure."""
    if not credentials.refresh_token:
        raise FormsError("No refresh token received; retry login and approve offline access")
    granted = getattr(credentials, "granted_scopes", None)
    if granted is not None and not set(SCOPES).issubset(set(granted)):
        raise FormsError("Both Forms read permissions must be granted; token not saved")
    serialized = credentials.to_json()
    token = json.loads(serialized)
    token["type"] = "authorized_user"  # google.auth.load_credentials_from_file requires this.
    if not all(token.get(key) for key in ("client_id", "client_secret", "refresh_token")):
        raise FormsError("Incomplete OAuth credentials; token not saved")
    token["scopes"] = list(SCOPES)
    body = json.dumps(token, ensure_ascii=False, indent=2) + "\n"
    destination = destination.expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                         suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            if os.name != "nt":
                os.chmod(temporary, 0o600)
            handle.write(body)
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination


def login(*, flow_factory=None) -> Path:
    # Fail before getpass can fall back to echoing a secret into redirected input/logs.
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise FormsError("Run login-google directly in an interactive PowerShell terminal")
    if flow_factory is None:
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow_factory = InstalledAppFlow.from_client_config
    client_id = input("Google desktop OAuth client ID: ")
    client_secret = getpass("Client secret (hidden): ")
    config = client_config(client_id, client_secret)
    print("Requesting read-only form definition and response access. Complete consent in your browser.")
    flow = flow_factory(config, scopes=list(SCOPES), autogenerate_code_verifier=True)
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1", bind_addr="127.0.0.1", port=0,
            open_browser=True, timeout_seconds=300, prompt="consent",
            authorization_prompt_message="Open this URL if the browser does not open: {url}",
            success_message="Google login received. Return to PowerShell for the final result.",
        )
        return save_token(credentials, default_token_path())
    except FormsError:
        raise
    except Exception as exc:
        # OAuth provider errors can contain token/code details. Do not print their body.
        raise FormsError(
            f"Google login failed ({type(exc).__name__}); check client credentials, test user access and consent"
        ) from None
