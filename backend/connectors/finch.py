"""HR rosters through Finch (one integration for Gusto, ADP, Paychex, Justworks, Rippling, ...).

How a connection is made: UAR Copilot is registered once as a Finch application (server env
FINCH_CLIENT_ID and FINCH_CLIENT_SECRET, with APP_URL + REDIRECT_PATH added as a redirect URI in
the Finch dashboard). A workspace owner clicks "Continue to Finch", the client's payroll admin
signs in to their provider inside Finch Connect, and Finch redirects back with a short-lived code
that the server exchanges for the connection's access token. The token is stored encrypted like
any other connection secret. FINCH_SANDBOX=finch (or provider) makes new sessions use Finch's
sandbox for testing.

What it pulls (read-only, products directory + individual + employment): every worker in the
directory with work email, name, manager, department, title, employment status, start and end
dates. Rows come out in the HR roster's canonical columns and load exactly like an uploaded
roster, with the raw Finch responses stored and hashed as the snapshot.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Optional

from backend.connectors.base import MAX_PAGES, ConnectorError, RosterPull, check, client

API = "https://api.tryfinch.com"
VERSION = "2020-09-17"
PRODUCTS = ["company", "directory", "individual", "employment"]
NEEDED = {"directory", "individual", "employment"}
REDIRECT_PATH = "/workspace/finch-callback"
PAGE = 500
BATCH = 500


def app_credentials() -> tuple[str, str]:
    cid = (os.getenv("FINCH_CLIENT_ID") or "").strip()
    secret = (os.getenv("FINCH_CLIENT_SECRET") or "").strip()
    if not cid or not secret:
        raise ConnectorError("This server isn't set up for Finch yet: FINCH_CLIENT_ID and FINCH_CLIENT_SECRET "
                             "need to be set on the backend.")
    return cid, secret


def _headers(token: Optional[str] = None) -> Dict[str, str]:
    h = {"Finch-API-Version": VERSION}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _finch_error(resp, what: str) -> None:
    """Raise a plain-language error for Finch's own error codes before the generic check."""
    if resp.status_code == 202:
        raise ConnectorError(f"{what}: Finch is still syncing data from the payroll provider. "
                             "Try again in a few minutes.")
    if resp.status_code in (400, 401, 403, 422):
        try:
            body = resp.json()
        except ValueError:
            body = {}
        code = body.get("finch_code") or body.get("code") or ""
        msg = body.get("message") or ""
        if code in ("reauthenticate_user", "invalid_token", "invalid_access_token") or resp.status_code == 401:
            raise ConnectorError(f"{what}: Finch no longer accepts this connection ({code or resp.status_code}). "
                                 "Remove it and connect the HR system again.")
        if code == "connection_already_exists":
            raise ConnectorError("Finch already has a connection for this company. Remove the old one in the "
                                 "Finch dashboard, or keep using the existing connection here.")
        if msg:
            raise ConnectorError(f"{what}: Finch said: {msg}")


def start_session(customer_id: str, customer_name: str, redirect_uri: str) -> str:
    """Create a Finch Connect session and return the URL to send the browser to."""
    cid, secret = app_credentials()
    body: Dict[str, Any] = {"customer_id": customer_id, "customer_name": customer_name[:255],
                            "products": PRODUCTS, "redirect_uri": redirect_uri, "minutes_to_expire": 60}
    sandbox = (os.getenv("FINCH_SANDBOX") or "").strip().lower()
    if sandbox in ("finch", "provider"):
        body["sandbox"] = sandbox
    with client(headers=_headers(), auth=(cid, secret)) as c:
        resp = c.post(f"{API}/connect/sessions", json=body)
    if resp.status_code == 401:
        raise ConnectorError("Finch refused this server's application credentials; check FINCH_CLIENT_ID and "
                             "FINCH_CLIENT_SECRET.")
    _finch_error(resp, "Start Finch Connect")
    out = check(resp, "Start Finch Connect")
    url = out.get("connect_url") if isinstance(out, dict) else None
    if not url:
        raise ConnectorError("Finch didn't return a Connect link.")
    return url


def exchange_code(code: str, redirect_uri: str) -> Dict[str, Any]:
    """Swap the code from the Connect redirect for the connection's access token and details."""
    cid, secret = app_credentials()
    with client(headers=_headers()) as c:
        resp = c.post(f"{API}/auth/token", json={"client_id": cid, "client_secret": secret, "code": code,
                                                 "redirect_uri": redirect_uri})
    if resp.status_code in (400, 401):
        raise ConnectorError("Finch didn't accept the sign-in code (it may have expired or been used already). "
                             "Start the connection again.")
    out = check(resp, "Finish Finch Connect")
    if not isinstance(out, dict) or not out.get("access_token"):
        raise ConnectorError("Finch didn't return an access token.")
    return out


def config_from_token(token: Dict[str, Any]) -> Dict[str, Any]:
    return {"provider_id": token.get("provider_id"), "connection_id": token.get("connection_id"),
            "company_id": token.get("company_id"), "company_name": token.get("customer_name"),
            "entity_ids": list(token.get("entity_ids") or []), "products": list(token.get("products") or []),
            "client_type": token.get("client_type")}


def validate(config: Dict[str, Any], secret: Dict[str, Any]) -> Dict[str, Any]:
    if not (secret.get("access_token") or "").strip():
        raise ConnectorError("Connect the HR system through Finch; there's no access token yet.")
    products = set(config.get("products") or [])
    if products and not NEEDED <= products:
        missing = ", ".join(sorted(NEEDED - products))
        raise ConnectorError(f"The Finch connection wasn't granted {missing}. Connect again and approve all "
                             "requested data.")
    keys = ("provider_id", "connection_id", "company_id", "company_name", "entity_ids", "products", "client_type")
    return {k: config.get(k) for k in keys if config.get(k) not in (None, "", [])}


def _provider(config: Dict[str, Any]) -> str:
    return (config.get("provider_id") or "the payroll provider").replace("_", " ").title()


def test(config: Dict[str, Any], secret: Dict[str, Any]) -> str:
    with client(headers=_headers(secret["access_token"].strip())) as c:
        resp = c.get(f"{API}/employer/directory", params={"limit": 1, **_entity(config, None)})
        _finch_error(resp, "Read the employee directory")
        body = check(resp, "Read the employee directory")
    count = (body.get("paging") or {}).get("count") if isinstance(body, dict) else None
    people = f" ({count} people)" if count is not None else ""
    return f"Read the employee directory from {_provider(config)} through Finch{people}."


def _entity(config: Dict[str, Any], entity: Optional[str]) -> Dict[str, Any]:
    return {"entity_ids": [entity]} if entity else {}


def _chunks(items: List[str], size: int) -> Iterable[List[str]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _directory(c, entity: Optional[str], raw: List[Any]) -> List[Dict[str, Any]]:
    people: List[Dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_PAGES):
        resp = c.get(f"{API}/employer/directory", params={"limit": PAGE, "offset": offset, **_entity({}, entity)})
        _finch_error(resp, "Read the employee directory")
        body = check(resp, "Read the employee directory")
        raw.append({"request": "directory", "entity_id": entity, "offset": offset, "response": body})
        page = body.get("individuals") or []
        people.extend(page)
        offset += len(page)
        total = (body.get("paging") or {}).get("count")
        if not page or (total is not None and offset >= total) or (total is None and len(page) < PAGE):
            return people
    raise ConnectorError("Read the employee directory: too many pages; stopped to be safe.")


def _batch(c, path: str, what: str, ids: List[str], entity: Optional[str], raw: List[Any]) -> Dict[str, Dict]:
    out: Dict[str, Dict] = {}
    for chunk in _chunks(ids, BATCH):
        resp = c.post(f"{API}/employer/{path}", params=_entity({}, entity),
                      json={"requests": [{"individual_id": i} for i in chunk]})
        _finch_error(resp, what)
        body = check(resp, what)
        raw.append({"request": path, "entity_id": entity, "response": body})
        for r in body.get("responses") or []:
            if r.get("code", 200) < 300 and isinstance(r.get("body"), dict):
                out[r["individual_id"]] = r["body"]
    return out


def _work_email(ind: Dict[str, Any]) -> Optional[str]:
    emails = ind.get("emails") or []
    work = [e.get("data") for e in emails if (e.get("type") or "") == "work" and e.get("data")]
    return work[0].strip().lower() if work else None


def pull_roster(config: Dict[str, Any], secret: Dict[str, Any]) -> RosterPull:
    raw: List[Any] = []
    warnings: List[str] = []
    entities = config.get("entity_ids") or []
    scopes: List[Optional[str]] = list(entities) if len(entities) > 1 else [None]
    people: List[Dict[str, Any]] = []
    individuals: Dict[str, Dict] = {}
    employment: Dict[str, Dict] = {}
    with client(headers=_headers(secret["access_token"].strip())) as c:
        for entity in scopes:
            found = _directory(c, entity, raw)
            ids = [p["id"] for p in found if p.get("id")]
            people.extend(found)
            individuals.update(_batch(c, "individual", "Read employee details", ids, entity, raw))
            employment.update(_batch(c, "employment", "Read employment details", ids, entity, raw))

    # The roster's employee ID is the payroll system's own ID when Finch has it, else Finch's.
    def key(fid: str) -> str:
        emp = employment.get(fid) or {}
        return str(emp.get("source_id") or emp.get("work_id") or fid)

    rows: List[Dict[str, Any]] = []
    no_email = no_end_date = 0
    seen = set()
    for p in people:
        fid = p.get("id")
        if not fid or fid in seen:
            continue
        seen.add(fid)
        ind = individuals.get(fid) or {}
        emp = employment.get(fid) or {}
        first = ind.get("preferred_name") or ind.get("first_name") or emp.get("first_name") or p.get("first_name")
        last = ind.get("last_name") or emp.get("last_name") or p.get("last_name")
        email = _work_email(ind)
        no_email += email is None
        manager = (emp.get("manager") or p.get("manager") or {}).get("id")
        status = emp.get("employment_status")
        if not status:
            active = emp.get("is_active", p.get("is_active"))
            status = None if active is None else ("active" if active else "inactive")
        end = emp.get("end_date")
        rehired = emp.get("latest_rehire_date")
        if end and rehired and str(rehired) > str(end):
            end = None  # left and came back: the old end date isn't a termination now
        if (status == "terminated" or (status is None and emp.get("is_active") is False)) and not end:
            no_end_date += 1
        rows.append({
            "employee_id": key(fid),
            "email": email,
            "name": " ".join(x for x in (first, last) if x) or None,
            "manager": key(manager) if manager else None,
            "department": ((emp.get("department") or p.get("department") or {}).get("name")),
            "title": emp.get("title"),
            "status": status,
            "hire_date": emp.get("start_date"),
            "termination_date": end,
        })
    if no_email:
        warnings.append(f"{no_email} person(s) have no work email in {_provider(config)}; their accounts can only "
                        "match by employee ID or name.")
    if no_end_date:
        warnings.append(f"{no_end_date} terminated person(s) have no end date in {_provider(config)}, so the "
                        "terminated-user rules can't flag their accounts. Add the dates in payroll or upload a "
                        "roster with them.")
    return RosterPull(f"{_provider(config)} via Finch", rows, raw, warnings)
