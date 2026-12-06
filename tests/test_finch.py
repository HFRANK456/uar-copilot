"""HR rosters through Finch, against recorded-format Finch responses (no network)."""
import json

import httpx
import pytest

from backend.connectors import finch
from backend.connectors.base import ConnectorError
from tests.test_campaigns_db import api  # noqa: F401  (fixture)
from tests.test_connectors import _add, mock_http, secret_key  # noqa: F401  (fixtures)

TOKEN = "finch-access-token-not-real"
SECRET = {"access_token": TOKEN}
CONFIG = {"provider_id": "gusto", "connection_id": "c-1", "company_name": "Acme",
          "products": ["company", "directory", "individual", "employment"], "entity_ids": ["e-1"]}

DIRECTORY = [
    {"id": "f-dana", "first_name": "Dana", "middle_name": None, "last_name": "Reyes", "manager": None,
     "department": {"name": "Executive"}, "is_active": True},
    {"id": "f-priya", "first_name": "Priya", "middle_name": None, "last_name": "Shah", "manager": {"id": "f-dana"},
     "department": {"name": "Engineering"}, "is_active": True},
    {"id": "f-jordan", "first_name": "Jordan", "middle_name": None, "last_name": "Kim", "manager": {"id": "f-priya"},
     "department": {"name": "Engineering"}, "is_active": False},
    {"id": "f-sam", "first_name": "Sam", "middle_name": None, "last_name": "Ortiz", "manager": {"id": "f-priya"},
     "department": {"name": "Engineering"}, "is_active": False},
]
INDIVIDUAL = {
    "f-dana": {"first_name": "Dana", "last_name": "Reyes", "preferred_name": None,
               "emails": [{"data": "dana@home.example", "type": "personal"}, {"data": "Dana.Reyes@acme.io", "type": "work"}]},
    "f-priya": {"first_name": "Priya", "last_name": "Shah", "preferred_name": None,
                "emails": [{"data": "priya.shah@acme.io", "type": "work"}]},
    "f-jordan": {"first_name": "Jordan", "last_name": "Kim", "preferred_name": None,
                 "emails": [{"data": "jordan.kim@acme.io", "type": "work"}]},
    "f-sam": {"first_name": "Samuel", "last_name": "Ortiz", "preferred_name": "Sam", "emails": None},
}
EMPLOYMENT = {
    "f-dana": {"title": "CEO", "employment_status": "active", "is_active": True, "start_date": "2019-03-01",
               "end_date": None, "source_id": "E100", "manager": None, "department": {"name": "Executive"}},
    "f-priya": {"title": "VP Engineering", "employment_status": "active", "is_active": True,
                "start_date": "2020-01-15", "end_date": None, "source_id": "E101", "manager": {"id": "f-dana"},
                "department": {"name": "Engineering"}},
    "f-jordan": {"title": "Engineer", "employment_status": "terminated", "is_active": False,
                 "start_date": "2022-02-01", "end_date": "2026-10-03", "source_id": "E103",
                 "manager": {"id": "f-priya"}, "department": {"name": "Engineering"}},
    # Terminated with no end date: can't drive the terminated-user rules, so it's called out.
    "f-sam": {"title": "Engineer", "employment_status": "terminated", "is_active": False,
              "start_date": "2021-01-01", "end_date": None, "source_id": None, "manager": {"id": "f-priya"},
              "department": {"name": "Engineering"}},
}


def finch_api(request, page_size=None):
    assert request.headers["Finch-API-Version"] == "2020-09-17"
    path = request.url.path
    if path == "/connect/sessions":
        assert request.headers["Authorization"].startswith("Basic ")
        body = json.loads(request.content)
        assert set(body["products"]) >= {"directory", "individual", "employment"}
        return httpx.Response(201, json={"session_id": "s-1",
                                         "connect_url": "https://connect.tryfinch.com/authorize?session=s-1"})
    if path == "/auth/token":
        body = json.loads(request.content)
        if body["code"] != "good-code":
            return httpx.Response(400, json={"code": 400, "finch_code": "invalid_grant", "message": "bad code"})
        return httpx.Response(200, json={
            "access_token": TOKEN, "token_type": "bearer", "connection_id": "c-1",
            "customer_id": finch_api.customer_id, "customer_name": "Acme", "client_type": "sandbox",
            "company_id": "co-1", "connection_type": "provider", "products": CONFIG["products"],
            "provider_id": "gusto", "entity_ids": ["e-1"]})
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    if path == "/employer/directory":
        q = dict(request.url.params)
        offset, limit = int(q.get("offset", 0)), int(q["limit"])
        limit = min(limit, page_size or limit)
        return httpx.Response(200, json={"paging": {"count": len(DIRECTORY), "offset": offset},
                                         "individuals": DIRECTORY[offset:offset + limit]})
    if path in ("/employer/individual", "/employer/employment"):
        data = INDIVIDUAL if path.endswith("individual") else EMPLOYMENT
        ids = [r["individual_id"] for r in json.loads(request.content)["requests"]]
        return httpx.Response(200, json={"responses": [{"individual_id": i, "code": 200, "body": data[i]} for i in ids]})
    return httpx.Response(404, json={"message": "not found"})


finch_api.customer_id = None


@pytest.fixture
def finch_env(monkeypatch):
    monkeypatch.setenv("FINCH_CLIENT_ID", "11111111-2222-3333-4444-555555555555")
    monkeypatch.setenv("FINCH_CLIENT_SECRET", "finch-secret-not-real")
    monkeypatch.setenv("APP_URL", "https://uar-copilot.vercel.app")


def test_validate():
    assert finch.validate(CONFIG, SECRET)["provider_id"] == "gusto"
    with pytest.raises(ConnectorError, match="access token"):
        finch.validate(CONFIG, {})
    with pytest.raises(ConnectorError, match="employment"):
        finch.validate({**CONFIG, "products": ["directory", "individual"]}, SECRET)


def test_pull_roster(mock_http, monkeypatch):
    monkeypatch.setattr(finch, "PAGE", 3)
    monkeypatch.setattr(finch, "BATCH", 3)
    mock_http.handler = finch_api
    pulled = finch.pull_roster(CONFIG, SECRET)
    rows = {r["employee_id"]: r for r in pulled.rows}
    assert set(rows) == {"E100", "E101", "E103", "f-sam"}
    assert rows["E100"]["email"] == "dana.reyes@acme.io"  # work email, not personal
    assert rows["E101"]["manager"] == "E100"  # manager given by the payroll ID, like a roster file
    jordan = rows["E103"]
    assert jordan["status"] == "terminated" and jordan["termination_date"] == "2026-10-03"
    assert jordan["name"] == "Jordan Kim" and jordan["title"] == "Engineer" and jordan["department"] == "Engineering"
    assert rows["f-sam"]["name"] == "Sam Ortiz" and rows["f-sam"]["email"] is None
    assert any("no work email" in w for w in pulled.warnings)
    assert any("no end date" in w for w in pulled.warnings)
    assert pulled.source == "Gusto via Finch"
    requests = [p["request"] for p in json.loads(pulled.raw_bytes())["pages"]]
    assert requests.count("directory") == 2 and requests.count("individual") == 2


def test_rehire_clears_old_end_date(mock_http, monkeypatch):
    rehired = {**EMPLOYMENT["f-jordan"], "employment_status": "active", "is_active": True,
               "latest_rehire_date": "2026-11-01"}
    monkeypatch.setitem(EMPLOYMENT, "f-jordan", rehired)
    mock_http.handler = finch_api
    jordan = next(r for r in finch.pull_roster(CONFIG, SECRET).rows if r["employee_id"] == "E103")
    assert jordan["termination_date"] is None and jordan["status"] == "active"


def test_errors_are_plain(mock_http):
    mock_http.handler = lambda r: httpx.Response(202, json={"code": 202, "finch_code": "sync_in_progress"})
    with pytest.raises(ConnectorError, match="still syncing"):
        finch.test(CONFIG, SECRET)
    mock_http.handler = lambda r: httpx.Response(401, json={"code": 401, "finch_code": "reauthenticate_user"})
    with pytest.raises(ConnectorError, match="connect the HR system again"):
        finch.pull_roster(CONFIG, SECRET)


def test_server_needs_finch_app(api, secret_key, monkeypatch):
    monkeypatch.delenv("FINCH_CLIENT_ID", raising=False)
    r = api.post("/connections/finch/session", json={"company_name": "Acme"})
    assert r.status_code == 422 and "FINCH_CLIENT_ID" in r.json()["detail"]


def test_connect_and_pull_roster_through_the_api(api, secret_key, mock_http, finch_env):
    mock_http.handler = finch_api
    r = api.post("/connections/finch/session", json={"company_name": "Acme"})
    assert r.status_code == 200, r.text
    assert r.json()["connect_url"].startswith("https://connect.tryfinch.com/")
    sent = json.loads(mock_http.calls[-1].content)
    assert sent["redirect_uri"] == "https://uar-copilot.vercel.app/workspace/finch-callback"
    wid = next(w["id"] for w in api.get("/workspaces").json()["workspaces"] if w["personal"])
    assert sent["customer_id"].startswith(f"{wid}.")

    # A code started from another workspace is refused.
    finch_api.customer_id = "00000000-0000-0000-0000-000000000000.abc"
    r = api.post("/connections/finch/complete", json={"code": "good-code"})
    assert r.status_code == 422 and "different workspace" in r.json()["detail"]
    assert api.get("/connections").json() == []

    assert api.post("/connections/finch/complete", json={"code": "stale"}).status_code == 422

    finch_api.customer_id = sent["customer_id"]
    r = api.post("/connections/finch/complete", json={"code": "good-code"})
    assert r.status_code == 201, r.text
    conn = r.json()
    assert conn["kind"] == "finch" and conn["status"] == "ok" and conn["provides"] == "hr_roster"
    assert conn["name"] == "Gusto via Finch (Acme)" and "4 people" in conn["message"]
    assert TOKEN not in r.text and TOKEN not in api.get("/connections").text

    cid = api.post("/campaigns", json={"name": "Finch roster"}).json()["id"]
    r = api.post(f"/campaigns/{cid}/sources/connection", json={"connection_id": conn["id"]})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["snapshot"]["kind"] == "hr_roster" and body["snapshot"]["source"] == "finch"
    assert body["counts"]["people_created"] == 4 and body["counts"]["managers_unresolved"] == 0
    assert any("no end date" in w for w in body["warnings"])

    # The roster drives the rules: terminated Jordan still holding AWS admin is critical.
    from tests.conftest import DATA
    r = api.post(f"/campaigns/{cid}/sources/access", data={"application": "AWS"},
                 files={"file": ("aws.csv", (DATA / "sample_app_access_aws.csv").read_bytes())})
    assert r.status_code == 201, r.text
    for item in api.post(f"/campaigns/{cid}/identities/resolve").json()["items"]:
        if item["status"] in ("ambiguous", "unmatched"):
            api.post(f"/campaigns/{cid}/identities/{item['account_id']}", json={"account_type": "external"})
    assert api.post(f"/campaigns/{cid}/analyze").status_code == 200
    severities = {i["native_id"]: i["severity"] for i in api.get(f"/campaigns/{cid}/review-items").json()["items"]
                  if "jordan" in i["native_id"]}
    assert "critical" in severities.values()

    ev = api.get(f"/campaigns/{cid}/evidence").json()
    pulled = [e for e in ev["events"] if e["type"] == "source.pulled"]
    assert pulled[0]["payload"]["kind"] == "finch" and TOKEN not in json.dumps(ev)
    assert ev["verification"]["valid"]
