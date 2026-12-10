"""Read-only Forms API collector with an injected authenticated transport."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

SCOPES = (
    "https://www.googleapis.com/auth/forms.body.readonly",
    "https://www.googleapis.com/auth/forms.responses.readonly",
)


class FormsError(ValueError):
    pass


def authorized_transport(credentials_path=None):
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    from google.oauth2 import service_account

    path = credentials_path or os.environ.get("GGD_GOOGLE_CREDENTIALS") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not path:
        from .google_login import default_token_path
        local_token = default_token_path()
        if local_token.is_file():
            path = str(local_token)
    if not path:
        # Check only the standard local ADC location; never search for arbitrary secret files.
        candidate = Path(os.environ.get("APPDATA", "")) / "gcloud/application_default_credentials.json"
        if candidate.is_file():
            path = str(candidate)
    if not path:
        raise FormsError("Google read credentials missing: run python -m analytics.customer login-google")
    info = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(info, dict):
        raise FormsError("Google credentials must be a JSON object")
    if info.get("type") == "authorized_user":
        credentials = Credentials.from_authorized_user_info(info, scopes=SCOPES)
    elif info.get("type") == "service_account":
        if info.get("token_uri") != "https://oauth2.googleapis.com/token":
            raise FormsError("Unexpected service account token endpoint")
        credentials = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    else:
        raise FormsError("Expected authorized-user token or service-account credentials; run login-google for desktop OAuth")
    return AuthorizedSession(credentials)


class FormsCollector:
    def __init__(self, transport, form_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", form_id or ""):
            raise FormsError("invalid API form ID; use the ID from /forms/d/<id>/edit")
        self.transport = transport
        self.form_id = form_id
        self.base = f"https://forms.googleapis.com/v1/forms/{form_id}"

    def _get(self, suffix="", params=None):
        response = self.transport.get(self.base + suffix, params=params, timeout=30)
        if response.status_code != 200:
            raise FormsError(f"Forms API HTTP {response.status_code}; check API enablement, scopes and form access")
        data = response.json()
        if not isinstance(data, dict):
            raise FormsError("invalid Forms API response")
        return data

    def get_schema(self):
        data = self._get()
        if data.get("formId") != self.form_id:
            raise FormsError("form ID mismatch")
        return data

    def responses(self):
        """Full reconciliation for initial dataset size; retain latest response revision."""
        records = {}
        token = None
        tokens = set()
        while True:
            params = {"pageSize": 1000}
            if token:
                params["pageToken"] = token
            data = self._get("/responses", params=params)
            for item in data.get("responses", []):
                response_id = item.get("responseId")
                if not response_id:
                    raise FormsError("response ID missing")
                try:
                    time = datetime.fromisoformat(item["lastSubmittedTime"].replace("Z", "+00:00"))
                    if time.utcoffset() is None:
                        raise ValueError("timezone missing")
                except (KeyError, ValueError, TypeError, AttributeError):
                    raise FormsError("invalid response submission timestamp") from None
                if response_id not in records or time >= records[response_id][0]:
                    records[response_id] = (time, {**item, "formId": self.form_id})
            token = data.get("nextPageToken")
            if not token:
                break
            if token in tokens:
                raise FormsError("repeated response page token")
            tokens.add(token)
        return [records[key][1] for key in sorted(records)]

    def snapshot(self):
        schema = self.get_schema()
        responses = self.responses()
        # Avoid silently mixing a changed form definition with the response snapshot.
        end_schema = self.get_schema()
        if schema.get("revisionId") != end_schema.get("revisionId"):
            raise FormsError("form definition changed during collection; retry before aggregation")
        return {"form_id": self.form_id, "collected_at": datetime.now(timezone.utc).isoformat(),
                "schema": schema, "responses": responses, "response_count": len(responses)}
