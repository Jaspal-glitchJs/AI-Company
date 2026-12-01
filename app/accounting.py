"""Direct QuickBooks Online and Xero connections (their official REST APIs, free developer accounts).

They appear on the Apps page like any other app connection (url "builtin://quickbooks" or "builtin://xero"),
so the same safety rules apply:
  - reading (queries, reports, company info) runs straight away;
  - creating or changing records waits for approval;
  - payments, deletions and voids always go to the owner (connections.owner_only).

Credentials and tokens live in the connection's headers (masked everywhere in the API and UI).
"""
from __future__ import annotations

import json
import re
import secrets
import time
from urllib.parse import urlencode

import httpx

from . import youtube as yt

KINDS = {
    "quickbooks": {
        "name": "QuickBooks Online",
        "auth_url": "https://appcenter.intuit.com/connect/oauth2",
        "token_url": "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
        "scopes": "com.intuit.quickbooks.accounting",
        "api": {"sandbox": "https://sandbox-quickbooks.api.intuit.com", "production": "https://quickbooks.api.intuit.com"},
        "signup": "https://developer.intuit.com",
    },
    "xero": {
        "name": "Xero",
        "auth_url": "https://login.xero.com/identity/connect/authorize",
        "token_url": "https://identity.xero.com/connect/token",
        # Apps created after 2 March 2026 must use Xero's granular scopes. Edit on the Apps page if Xero rejects one.
        "scopes": ("offline_access accounting.invoices accounting.payments accounting.banktransactions "
                   "accounting.manualjournals accounting.contacts accounting.settings "
                   "accounting.reports.profitandloss.read accounting.reports.balancesheet.read "
                   "accounting.reports.trialbalance.read"),
        "api": {"production": "https://api.xero.com/api.xro/2.0"},
        "signup": "https://developer.xero.com/app/manage",
    },
    "youtube": {
        "name": "YouTube",
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "scopes": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly",
        "extra_auth": {"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"},
        "api": {"production": "https://www.googleapis.com/youtube/v3"},
        "signup": "https://console.cloud.google.com/apis/library/youtube.googleapis.com",
    },
}
ACCOUNTING_KINDS = ("quickbooks", "xero")
ACCOUNTING_DEPTS = ["Accounting & Bookkeeping Services", "Tax Services", "Financial Services & Advisory",
                    "Corporate Operations & Internal Finance", "Executive Leadership"]
RESULT_CHARS = 8000
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,40}$")


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


QB_TOOLS = [
    {"name": "QUERY_RECORDS", "annotations": {"readOnlyHint": True},
     "description": "Read records with QuickBooks' query language, e.g. \"SELECT * FROM Invoice WHERE TxnDate >= "
                    "'2026-01-01' MAXRESULTS 100\". Entities: Account, Customer, Vendor, Invoice, Bill, Payment, "
                    "Purchase, Deposit, JournalEntry, Item, TaxCode, Employee, Class, Department.",
     "input_schema": _obj({"query": {"type": "string"}}, ["query"])},
    {"name": "GET_REPORT", "annotations": {"readOnlyHint": True},
     "description": "Run a report: ProfitAndLoss, BalanceSheet, TrialBalance, CashFlow, GeneralLedger, "
                    "AgedReceivables, AgedPayables, CustomerSales, VendorExpenses.",
     "input_schema": _obj({"report": {"type": "string"}, "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                           "end_date": {"type": "string", "description": "YYYY-MM-DD"},
                           "accounting_method": {"type": "string", "enum": ["Accrual", "Cash"]}}, ["report"])},
    {"name": "GET_COMPANY_INFO", "annotations": {"readOnlyHint": True},
     "description": "The company's name, country, fiscal year and settings.", "input_schema": _obj({})},
    {"name": "CREATE_RECORD",
     "description": "Create a record (e.g. Invoice, Bill, JournalEntry, Customer, Vendor) from QuickBooks API JSON.",
     "input_schema": _obj({"entity": {"type": "string"}, "data": {"type": "object"}}, ["entity", "data"])},
    {"name": "UPDATE_RECORD",
     "description": "Change a record. data must include Id and SyncToken (read the record first); only the "
                    "fields you send are changed.",
     "input_schema": _obj({"entity": {"type": "string"}, "data": {"type": "object"}}, ["entity", "data"])},
    {"name": "DELETE_RECORD", "annotations": {"destructiveHint": True},
     "description": "Delete a transaction. Always needs the owner.",
     "input_schema": _obj({"entity": {"type": "string"}, "id": {"type": "string"}, "sync_token": {"type": "string"}},
                          ["entity", "id", "sync_token"])},
]

XERO_TOOLS = [
    {"name": "GET_RECORDS", "annotations": {"readOnlyHint": True},
     "description": "Read records: endpoint is Invoices, Contacts, Accounts, BankTransactions, Payments, "
                    "ManualJournals, Items, TaxRates, CreditNotes or TrackingCategories. Optional id, a Xero "
                    "'where' filter (e.g. Status==\"AUTHORISED\") and page.",
     "input_schema": _obj({"endpoint": {"type": "string"}, "id": {"type": "string"}, "where": {"type": "string"},
                           "page": {"type": "integer"}}, ["endpoint"])},
    {"name": "GET_REPORT", "annotations": {"readOnlyHint": True},
     "description": "Run a report: ProfitAndLoss, BalanceSheet, TrialBalance, BankSummary, AgedReceivablesByContact, "
                    "AgedPayablesByContact. params e.g. {\"fromDate\": \"2026-01-01\", \"toDate\": \"2026-03-31\"} "
                    "or {\"date\": \"2026-03-31\"}.",
     "input_schema": _obj({"report": {"type": "string"}, "params": {"type": "object"}}, ["report"])},
    {"name": "GET_ORGANISATION", "annotations": {"readOnlyHint": True},
     "description": "The organisation's name, country, base currency and financial year.", "input_schema": _obj({})},
    {"name": "CREATE_RECORD",
     "description": "Create records (endpoint e.g. Invoices, Contacts, ManualJournals, BankTransactions) from Xero "
                    "API JSON, e.g. data {\"Invoices\": [...]}.",
     "input_schema": _obj({"endpoint": {"type": "string"}, "data": {"type": "object"}}, ["endpoint", "data"])},
    {"name": "UPDATE_RECORD",
     "description": "Change one record by id. Setting Status to DELETED or VOIDED always needs the owner.",
     "input_schema": _obj({"endpoint": {"type": "string"}, "id": {"type": "string"}, "data": {"type": "object"}},
                          ["endpoint", "id", "data"])},
]


def tools_for(kind: str) -> list[dict]:
    return {"quickbooks": QB_TOOLS, "youtube": yt.YT_TOOLS}.get(kind, XERO_TOOLS)


def kind_of(url: str) -> str | None:
    if url.startswith("builtin://"):
        k = url[len("builtin://"):].split("?")[0]
        return k if k in KINDS else None
    return None


def destructive_args(arguments: dict) -> bool:
    """A status change to DELETED/VOIDED counts as a deletion (owner only)."""
    data = arguments.get("data") if isinstance(arguments, dict) else None
    blob = json.dumps(data or {}).upper()
    return bool(re.search(r'"STATUS"\s*:\s*"(DELETED|VOIDED)"', blob))


class AccountingError(Exception):
    pass


class Accounting:
    """OAuth and API calls for the built-in accounting connections. `save_headers(cid, headers)` persists tokens."""

    def __init__(self, conns, transport: httpx.AsyncBaseTransport | None = None, files=None):
        self.conns = conns
        self.transport = transport
        self.files = files
        self._states: dict[str, tuple[int, float]] = {}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=60, transport=self.transport)

    # ---- connect ----------------------------------------------------------
    def auth_link(self, conn: dict, redirect_uri: str) -> str:
        kind = kind_of(conn["url"])
        k, h = KINDS[kind], conn["headers"]
        state = secrets.token_urlsafe(16)
        self._states = {s: v for s, v in self._states.items() if v[1] > time.time()}
        self._states[state] = (conn["id"], time.time() + 900)
        return k["auth_url"] + "?" + urlencode({"response_type": "code", "client_id": h.get("client_id", ""),
                                                "redirect_uri": redirect_uri, "scope": h.get("scopes") or k["scopes"],
                                                "state": state, **k.get("extra_auth", {})})

    def conn_for_state(self, state: str) -> int | None:
        v = self._states.pop(state or "", None)
        return v[0] if v and v[1] > time.time() else None

    async def finish_connect(self, cid: int, code: str, redirect_uri: str, realm_id: str = "") -> str:
        conn = self.conns.get(cid)
        kind = kind_of(conn["url"])
        h = dict(conn["headers"])
        tok = await self._token_request(kind, h, {"grant_type": "authorization_code", "code": code,
                                                  "redirect_uri": redirect_uri})
        h.update(tok)
        if kind == "quickbooks":
            if not realm_id:
                raise AccountingError("QuickBooks did not say which company was chosen.")
            h["realm_id"] = realm_id
        elif kind == "youtube":
            async with self._client() as c:
                r = await c.get(f"{yt.API}/channels", params={"part": "snippet", "mine": "true"},
                                headers={"Authorization": f"Bearer {h['access_token']}"})
            items = r.json().get("items") if r.status_code < 400 else None
            if not items:
                raise AccountingError(f"Signed in to Google, but no YouTube channel was found ({r.status_code}). "
                                      "Create a channel on youtube.com first, or pick the Google account that owns it.")
            h["tenant_name"] = items[0]["snippet"]["title"]
        else:
            async with self._client() as c:
                r = await c.get("https://api.xero.com/connections",
                                 headers={"Authorization": f"Bearer {h['access_token']}"})
            if r.status_code >= 400 or not r.json():
                raise AccountingError(f"Xero connected, but no organisation was shared ({r.status_code}).")
            org = r.json()[0]
            h["tenant_id"], h["tenant_name"] = org["tenantId"], org.get("tenantName", "")
        self.conns.update(cid, headers=h)
        return h.get("tenant_name") or h.get("realm_id", "")

    async def _token_request(self, kind: str, h: dict, form: dict) -> dict:
        async with self._client() as c:
            r = await c.post(KINDS[kind]["token_url"], data=form, auth=(h.get("client_id", ""), h.get("client_secret", "")),
                             headers={"Accept": "application/json"})
        if r.status_code >= 400:
            raise AccountingError(f"{KINDS[kind]['name']} sign-in failed ({r.status_code}): {r.text[:300]}")
        d = r.json()
        return {"access_token": d["access_token"], "refresh_token": d.get("refresh_token", h.get("refresh_token", "")),
                "expires_at": str(int(time.time()) + int(d.get("expires_in", 1800)) - 60)}

    async def _access(self, conn: dict) -> tuple[str, dict]:
        kind, h = kind_of(conn["url"]), dict(conn["headers"])
        if not h.get("refresh_token"):
            raise AccountingError(f"{conn['name']} is not signed in yet. Click 'Sign in' on the Apps page.")
        if int(h.get("expires_at") or 0) <= time.time():
            h.update(await self._token_request(kind, h, {"grant_type": "refresh_token",
                                                         "refresh_token": h["refresh_token"]}))
            self.conns.update(conn["id"], headers=h)
        return h["access_token"], h

    # ---- calls --------------------------------------------------------------
    async def call(self, conn: dict, tool: str, args: dict, task_id: int | None = None) -> tuple[str, bool]:
        try:
            kind = kind_of(conn["url"])
            token, h = await self._access(conn)
            if kind == "youtube":
                async with self._client() as c:
                    r = await yt.call(c, token, tool, args, file_data=self._task_file(task_id))
            else:
                r = await (self._quickbooks(conn, h, token, tool, args) if kind == "quickbooks"
                           else self._xero(h, token, tool, args))
        except (AccountingError, yt.YouTubeError) as e:
            return f"Error: {e}", True
        except (httpx.TransportError, httpx.TimeoutException) as e:
            return f"Error: could not reach {conn['name']} ({type(e).__name__})", True
        text = r.text
        if r.status_code >= 400:
            return f"Error {r.status_code} from {conn['name']}: {text[:1500]}", True
        try:
            text = json.dumps(r.json(), ensure_ascii=False)
        except ValueError:
            pass
        if len(text) > RESULT_CHARS:
            text = text[:RESULT_CHARS] + "\n…(cut; ask for fewer records or a shorter date range)"
        return text, False

    def _task_file(self, task_id: int | None):
        if self.files is None or task_id is None:
            return None

        def get(fid) -> tuple[str, bytes]:
            f = next((f for f in self.files.for_task(task_id) if f["id"] == int(fid or 0)), None)
            if not f:
                raise yt.YouTubeError(f"No file #{fid} on this task. Use list_files.")
            return f["name"], self.files.data(f)
        return get

    @staticmethod
    def _name(value, what: str) -> str:
        v = str(value or "")
        if not _NAME.match(v):
            raise AccountingError(f"'{v}' is not a valid {what} name")
        return v

    async def _quickbooks(self, conn, h, token, tool, a):
        env = "production" if "env=production" in conn["url"] else "sandbox"
        base = f"{KINDS['quickbooks']['api'][env]}/v3/company/{h.get('realm_id', '')}"
        hdr = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        mv = {"minorversion": "75"}
        async with self._client() as c:
            if tool == "QUERY_RECORDS":
                return await c.get(f"{base}/query", params={"query": a.get("query", ""), **mv}, headers=hdr)
            if tool == "GET_REPORT":
                p = {k: v for k, v in (("start_date", a.get("start_date")), ("end_date", a.get("end_date")),
                                       ("accounting_method", a.get("accounting_method"))) if v}
                return await c.get(f"{base}/reports/{self._name(a.get('report'), 'report')}", params={**p, **mv},
                                   headers=hdr)
            if tool == "GET_COMPANY_INFO":
                return await c.get(f"{base}/companyinfo/{h.get('realm_id', '')}", params=mv, headers=hdr)
            entity = self._name(a.get("entity"), "record").lower()
            if tool == "CREATE_RECORD":
                return await c.post(f"{base}/{entity}", params=mv, json=a.get("data") or {}, headers=hdr)
            if tool == "UPDATE_RECORD":
                return await c.post(f"{base}/{entity}", params=mv, json={**(a.get("data") or {}), "sparse": True},
                                    headers=hdr)
            if tool == "DELETE_RECORD":
                return await c.post(f"{base}/{entity}", params={"operation": "delete", **mv},
                                    json={"Id": str(a.get("id")), "SyncToken": str(a.get("sync_token"))}, headers=hdr)
        raise AccountingError(f"Unknown QuickBooks tool {tool}")

    async def _xero(self, h, token, tool, a):
        base = KINDS["xero"]["api"]["production"]
        hdr = {"Authorization": f"Bearer {token}", "xero-tenant-id": h.get("tenant_id", ""), "Accept": "application/json"}
        async with self._client() as c:
            if tool == "GET_RECORDS":
                url = f"{base}/{self._name(a.get('endpoint'), 'endpoint')}"
                if a.get("id"):
                    url += "/" + re.sub(r"[^A-Za-z0-9-]", "", str(a["id"]))
                p = {k: v for k, v in (("where", a.get("where")), ("page", a.get("page"))) if v}
                return await c.get(url, params=p, headers=hdr)
            if tool == "GET_REPORT":
                return await c.get(f"{base}/Reports/{self._name(a.get('report'), 'report')}",
                                   params=a.get("params") or {}, headers=hdr)
            if tool == "GET_ORGANISATION":
                return await c.get(f"{base}/Organisation", headers=hdr)
            endpoint = self._name(a.get("endpoint"), "endpoint")
            if tool == "CREATE_RECORD":
                return await c.put(f"{base}/{endpoint}", json=a.get("data") or {}, headers=hdr)
            if tool == "UPDATE_RECORD":
                rid = re.sub(r"[^A-Za-z0-9-]", "", str(a.get("id", "")))
                return await c.post(f"{base}/{endpoint}/{rid}", json=a.get("data") or {}, headers=hdr)
        raise AccountingError(f"Unknown Xero tool {tool}")
