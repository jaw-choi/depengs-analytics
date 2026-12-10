from copy import deepcopy

import pytest

from analytics.customer.forms_io import FormsCollector, FormsError


class Response:
    status_code = 200

    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class Transport:
    def __init__(self, data):
        self.data = iter(data)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return Response(next(self.data))


def item(response_id="a", time="2026-12-09T01:00:00Z"):
    return {"responseId": response_id, "lastSubmittedTime": time, "answers": {}}


def test_all_pages_latest_revision_and_form_id():
    old = item(time="2026-12-09T01:00:00.900Z")
    new = item(time="2026-12-09T01:00:00.950Z")
    t = Transport([{"responses": [old], "nextPageToken": "next"}, {"responses": [new, item("b")]}])
    result = FormsCollector(t, "form-1").responses()
    assert len(result) == 2
    assert result[0]["lastSubmittedTime"] == new["lastSubmittedTime"]
    assert all(r["formId"] == "form-1" for r in result)
    assert t.calls[1][1]["params"]["pageToken"] == "next"


def test_repeated_page_token_rejected():
    t = Transport([{"nextPageToken": "same"}, {"nextPageToken": "same"}])
    with pytest.raises(FormsError, match="repeated"):
        FormsCollector(t, "form-1").responses()


def test_empty_snapshot_is_valid_zero_not_failure():
    schema = {"formId": "form-1", "revisionId": "rev-1"}
    result = FormsCollector(Transport([schema, {}, schema]), "form-1").snapshot()
    assert result["response_count"] == 0


def test_schema_change_rejected():
    with pytest.raises(FormsError, match="changed"):
        FormsCollector(Transport([{"formId": "f", "revisionId": "a"}, {},
                                  {"formId": "f", "revisionId": "b"}]), "f").snapshot()


@pytest.mark.parametrize("value", [None, "", "https://forms.gle/a", "x/y"])
def test_invalid_form_id(value):
    with pytest.raises(FormsError):
        FormsCollector(Transport([]), value)


@pytest.mark.parametrize("record", [{}, item(time="bad"), item(time="2026-12-09T01:00:00")])
def test_invalid_response_rejected(record):
    with pytest.raises(FormsError):
        FormsCollector(Transport([{"responses": [record]}]), "f").responses()
