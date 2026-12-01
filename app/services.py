"""Free online services the agents can use as tools.

- search_web        Tavily (free key, ~1,000 searches/month)
- read_webpage      Jina Reader (works without a key; a free key raises limits)
- uk_company_lookup UK Companies House (free key)
- us_company_filings SEC EDGAR (free, no key; SEC asks for a contact email in the User-Agent)
- generate_image    ModelScope (Alibaba) Qwen-Image, strong at text inside images (free daily API allowance),
                    falling back to Cloudflare Workers AI, FLUX schnell (free daily allowance)

Each tool only appears for agents whose department may use it, and only once its key/setting is saved.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re

import httpx

LIMIT = 8000

SERVICES = [
    {"id": "tavily", "name": "Tavily web search", "tool": "search_web", "needs": ["key"],
     "key_url": "https://app.tavily.com", "free": "1,000 searches a month, no card",
     "about": "Lets every agent search the web (works with any AI model, not only Claude)."},
    {"id": "jina", "name": "Jina Reader", "tool": "read_webpage", "needs": [],
     "key_url": "https://jina.ai/reader", "free": "Works without a key (rate-limited); a free key raises limits",
     "about": "Turns any web page into clean text so agents can read articles, rules and competitor sites."},
    {"id": "companies_house", "name": "UK Companies House", "tool": "uk_company_lookup", "needs": ["key"],
     "key_url": "https://developer.company-information.service.gov.uk/get-started", "free": "Free key, 600 requests / 5 min",
     "about": "Official UK company data: search companies, profile, officers, filing history."},
    {"id": "sec_edgar", "name": "US SEC EDGAR", "tool": "us_company_filings", "needs": ["contact"],
     "key_url": "https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data", "free": "Free, no key",
     "about": "Official US public-company filings and financial facts. The SEC asks for a contact email in requests."},
    {"id": "cloudflare", "name": "Cloudflare Workers AI images", "tool": "generate_image", "needs": ["key", "account"],
     "key_url": "https://dash.cloudflare.com/profile/api-tokens", "free": "About 100+ small images a day free",
     "about": "Free AI image generation (FLUX) for marketing visuals and social posts."},
    {"id": "modelscope", "name": "ModelScope Qwen-Image", "tool": "generate_image", "needs": ["key"],
     "key_url": "https://modelscope.cn/my/myaccesstoken",
     "free": "Free daily API allowance (account must be verified with Alibaba Cloud)",
     "about": "Better free images (Qwen-Image, open source): sharp text in graphics, good for LinkedIn posts. "
              "Used first when set; Cloudflare is the backup. Only marketing prompts go here, never client data."},
]
MODELSCOPE = "https://api-inference.modelscope.cn/v1"
MODELSCOPE_MODEL = "Qwen/Qwen-Image"
BY_ID = {s["id"]: s for s in SERVICES}
BY_TOOL = {s["tool"]: s for s in SERVICES}

RESEARCH_DEPTS = ["Executive Leadership", "Marketing", "Sales & Business Development",
                  "Revenue Operations & Client Success", "Accounting & Bookkeeping Services", "Tax Services",
                  "Financial Services & Advisory", "Quality, Risk, Compliance & Legal",
                  "Technology, Data, AI & Cybersecurity", "People, Talent & Learning",
                  "Corporate Operations & Internal Finance"]
COMPANY_DEPTS = ["Executive Leadership", "Marketing", "Sales & Business Development",
                 "Revenue Operations & Client Success", "Accounting & Bookkeeping Services", "Tax Services",
                 "Financial Services & Advisory", "Quality, Risk, Compliance & Legal"]
DEPTS = {
    "search_web": RESEARCH_DEPTS, "read_webpage": RESEARCH_DEPTS,
    "uk_company_lookup": COMPANY_DEPTS, "us_company_filings": COMPANY_DEPTS,
    "generate_image": ["Marketing", "Executive Leadership", "Sales & Business Development"],
}

S = {"type": "string"}


def _tool(name, description, props):
    return {"name": name, "description": description, "strict": True,
            "input_schema": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}}


TOOL_DEFS = {
    "search_web": _tool("search_web", "Search the web for current information (news, rules, companies, prices). "
                        "Returns titles, URLs and short extracts; use read_webpage to read a result in full.",
                        {"query": S, "max_results": {"type": "integer", "description": "1-10, usually 5"}}),
    "read_webpage": _tool("read_webpage", "Read a web page as clean text (articles, government guidance, websites).",
                          {"url": {**S, "description": "Full https:// URL"}}),
    "uk_company_lookup": _tool("uk_company_lookup", "UK Companies House (official). action 'search' finds companies by "
                               "name; 'profile', 'officers' or 'filings' need the company number.",
                               {"action": {"type": "string", "enum": ["search", "profile", "officers", "filings"]},
                                "query": {**S, "description": "Company name for search, or company number"}}),
    "us_company_filings": _tool("us_company_filings", "US SEC EDGAR (official). action 'find' looks up a public company "
                                "by name or ticker; 'filings' lists recent filings; 'facts' gives key financial facts. "
                                "'filings'/'facts' need the CIK from 'find'.",
                                {"action": {"type": "string", "enum": ["find", "filings", "facts"]},
                                 "query": {**S, "description": "Name or ticker for find; CIK number otherwise"}}),
    "generate_image": _tool("generate_image", "Create an image (marketing visual, social post graphic, illustration). "
                            "Describe the scene, style, colours and any text. Saved as a PNG file on the task.",
                            {"prompt": S, "file_name": {**S, "description": "e.g. 'LinkedIn post - year end tips'"}}),
}


def _clip(text: str) -> str:
    return text if len(text) <= LIMIT else text[:LIMIT] + f"\n[...truncated, {len(text) - LIMIT} more characters]"


class Services:
    def __init__(self, db, transport: httpx.AsyncBaseTransport | None = None):
        self.db = db
        self.transport = transport

    # ---- configuration (stored with the other keys, never shown in full) ----
    def config(self, sid: str) -> dict:
        row = self.db.one("SELECT api_key, base_url FROM api_keys WHERE provider=?", (f"svc:{sid}",))
        extra = {}
        if row and row["base_url"]:
            try:
                extra = json.loads(row["base_url"])
            except json.JSONDecodeError:
                extra = {}
        return {"key": (row or {}).get("api_key") or "", **extra}

    def save(self, sid: str, key: str | None = None, account: str | None = None, contact: str | None = None) -> None:
        cur = self.config(sid)
        extra = {k: v for k, v in cur.items() if k != "key"}
        if account is not None:
            extra["account"] = account.strip()
        if contact is not None:
            extra["contact"] = contact.strip()
        self.db.save_api_key(f"svc:{sid}", key.strip() if key is not None else None, json.dumps(extra))

    def remove(self, sid: str) -> None:
        self.db.delete_api_key(f"svc:{sid}")

    def ready(self, sid: str) -> bool:
        s, c = BY_ID[sid], self.config(sid)
        return all(c.get(n) for n in s["needs"])

    def tools_for_department(self, department: str) -> list[dict]:
        names = dict.fromkeys(s["tool"] for s in SERVICES if self.ready(s["id"]) and department in DEPTS[s["tool"]])
        return [TOOL_DEFS[n] for n in names]

    # ---- calls ---------------------------------------------------------------
    def _client(self, timeout=60, headers=None):
        return httpx.AsyncClient(timeout=timeout, transport=self.transport, headers=headers or {},
                                 follow_redirects=True)

    async def call(self, tool: str, inp: dict, *, save_file=None) -> str:
        try:
            if tool == "search_web":
                return await self._tavily(inp)
            if tool == "read_webpage":
                return await self._jina(inp)
            if tool == "uk_company_lookup":
                return await self._companies_house(inp)
            if tool == "us_company_filings":
                return await self._edgar(inp)
            if tool == "generate_image":
                return await self._image(inp, save_file)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            hint = " (check the key on the Tools page)" if code in (401, 403) else \
                " (free limit reached for now; try later)" if code == 429 else ""
            return f"Error from {BY_TOOL[tool]['name']}: HTTP {code}{hint}. {e.response.text[:200]}"
        except (httpx.TransportError, httpx.TimeoutException) as e:
            return f"Error: could not reach {BY_TOOL[tool]['name']} ({type(e).__name__})."
        return f"Unknown tool {tool}"

    async def _tavily(self, inp):
        n = max(1, min(10, int(inp.get("max_results") or 5)))
        async with self._client() as c:
            r = await c.post("https://api.tavily.com/search",
                             headers={"Authorization": f"Bearer {self.config('tavily')['key']}"},
                             json={"query": inp.get("query", ""), "max_results": n, "include_answer": True})
        r.raise_for_status()
        d = r.json()
        lines = [f"Answer summary: {d['answer']}"] if d.get("answer") else []
        for i, res in enumerate(d.get("results") or [], 1):
            lines.append(f"{i}. {res.get('title', '')}\n   {res.get('url', '')}\n   {(res.get('content') or '')[:500]}")
        return _clip("\n".join(lines) or "No results.")

    async def _jina(self, inp):
        url = (inp.get("url") or "").strip()
        if not re.match(r"^https?://", url):
            return "Please give a full URL starting with https://"
        key = self.config("jina").get("key")
        headers = {"Accept": "text/plain", **({"Authorization": f"Bearer {key}"} if key else {})}
        async with self._client(timeout=90, headers=headers) as c:
            r = await c.get("https://r.jina.ai/" + url)
        r.raise_for_status()
        return _clip(r.text.strip() or "The page had no readable text.")

    async def _companies_house(self, inp):
        key, action, q = self.config("companies_house")["key"], inp.get("action"), (inp.get("query") or "").strip()
        base = "https://api.company-information.service.gov.uk"
        num = re.sub(r"[^A-Za-z0-9]", "", q).upper()
        path, params = {"search": ("/search/companies", {"q": q, "items_per_page": 10}),
                        "profile": (f"/company/{num}", {}),
                        "officers": (f"/company/{num}/officers", {"items_per_page": 20}),
                        "filings": (f"/company/{num}/filing-history", {"items_per_page": 20})}.get(action, (None, None))
        if not path:
            return "action must be search, profile, officers or filings"
        auth = "Basic " + base64.b64encode(f"{key}:".encode()).decode()
        async with self._client(headers={"Authorization": auth}) as c:
            r = await c.get(base + path, params=params)
        if r.status_code == 404:
            return "Not found at Companies House. Check the company number (8 characters, e.g. 01234567)."
        r.raise_for_status()
        d = r.json()
        if action == "search":
            rows = [f"{i.get('title')} | No. {i.get('company_number')} | {i.get('company_status')} | "
                    f"{i.get('address_snippet', '')} | incorporated {i.get('date_of_creation', '')}"
                    for i in d.get("items") or []]
            return _clip("\n".join(rows) or "No companies found.")
        if action == "profile":
            keep = {k: d.get(k) for k in ("company_name", "company_number", "company_status", "type",
                                           "date_of_creation", "sic_codes", "registered_office_address",
                                           "accounts", "confirmation_statement", "has_charges", "has_insolvency_history")}
            return _clip(json.dumps(keep, indent=1))
        if action == "officers":
            rows = [f"{o.get('name')} | {o.get('officer_role')} | appointed {o.get('appointed_on', '')}"
                    f"{' | resigned ' + o['resigned_on'] if o.get('resigned_on') else ''}" for o in d.get("items") or []]
            return _clip("\n".join(rows) or "No officers listed.")
        rows = [f"{f.get('date')} | {f.get('category')} | {f.get('description')} | {f.get('type')}"
                for f in d.get("items") or []]
        return _clip("\n".join(rows) or "No filings listed.")

    async def _edgar(self, inp):
        contact = self.config("sec_edgar").get("contact", "")
        headers = {"User-Agent": f"AI Company research {contact}", "Accept-Encoding": "gzip, deflate"}
        action, q = inp.get("action"), (inp.get("query") or "").strip()
        async with self._client(headers=headers) as c:
            if action == "find":
                r = await c.get("https://www.sec.gov/files/company_tickers.json")
                r.raise_for_status()
                ql = q.lower()
                hits = [v for v in r.json().values() if ql == v["ticker"].lower() or ql in v["title"].lower()][:10]
                return "\n".join(f"{h['title']} | ticker {h['ticker']} | CIK {h['cik_str']}" for h in hits) or \
                    "No US public company matched. (EDGAR covers SEC-registered companies only.)"
            cik = re.sub(r"\D", "", q).zfill(10)
            if action == "filings":
                r = await c.get(f"https://data.sec.gov/submissions/CIK{cik}.json")
                r.raise_for_status()
                d = r.json()
                rec = d.get("filings", {}).get("recent", {})
                rows = [f"{rec['filingDate'][i]} | {rec['form'][i]} | {rec.get('primaryDocDescription', [''] * 99)[i]} | "
                        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{rec['accessionNumber'][i].replace('-', '')}/"
                        f"{rec['primaryDocument'][i]}" for i in range(min(20, len(rec.get("form", []))))]
                return _clip(f"{d.get('name')} (CIK {int(cik)})\n" + "\n".join(rows))
            if action == "facts":
                r = await c.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
                r.raise_for_status()
                d = r.json()
                gaap = d.get("facts", {}).get("us-gaap", {})
                out = [f"{d.get('entityName')} (CIK {int(cik)}): latest annual (10-K) values"]
                for tag in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "NetIncomeLoss",
                            "Assets", "Liabilities", "StockholdersEquity", "CashAndCashEquivalentsAtCarryingValue",
                            "OperatingIncomeLoss", "EarningsPerShareBasic"):
                    units = gaap.get(tag, {}).get("units", {})
                    vals = [v for u in units.values() for v in u if v.get("form") == "10-K" and v.get("fp") == "FY"]
                    if vals:
                        v = sorted(vals, key=lambda x: x.get("end", ""))[-1]
                        out.append(f"{tag}: {v['val']:,} (period ending {v.get('end')}, filed {v.get('filed')})")
                return _clip("\n".join(out))
        return "action must be find, filings or facts"

    poll_seconds = 4

    async def _image(self, inp, save_file):
        if self.ready("modelscope"):
            try:
                data = await self._modelscope_image(inp.get("prompt", "")[:2000])
                name = (inp.get("file_name") or "image").strip()
                if save_file is None:
                    return "Image created (not saved: no task)."
                return save_file(name if name.lower().endswith((".png", ".jpg")) else name + ".png", data)
            except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as e:
                if not self.ready("cloudflare"):
                    return f"Error from ModelScope: {str(e)[:300]}"
        return await self._cloudflare_image(inp, save_file)

    async def _modelscope_image(self, prompt: str) -> bytes:
        key = self.config("modelscope")["key"]
        auth = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        async with self._client(timeout=60) as c:
            r = await c.post(f"{MODELSCOPE}/images/generations", json={"model": MODELSCOPE_MODEL, "prompt": prompt},
                             headers={**auth, "X-ModelScope-Async-Mode": "true"})
            r.raise_for_status()
            task = r.json()["task_id"]
            for _ in range(60):               # up to about 4 minutes
                await asyncio.sleep(self.poll_seconds)
                r = await c.get(f"{MODELSCOPE}/tasks/{task}",
                                headers={**auth, "X-ModelScope-Task-Type": "image_generation"})
                r.raise_for_status()
                d = r.json()
                status = str(d.get("task_status", "")).upper()
                if status.startswith("SUCCEED"):
                    img = await c.get(d["output_images"][0])
                    img.raise_for_status()
                    return img.content
                if status in ("FAILED", "CANCELED", "CANCELLED"):
                    raise RuntimeError(f"image failed: {json.dumps(d)[:200]}")
        raise RuntimeError("the image took too long")

    async def _cloudflare_image(self, inp, save_file):
        cfg = self.config("cloudflare")
        url = (f"https://api.cloudflare.com/client/v4/accounts/{cfg['account']}/ai/run/"
               "@cf/black-forest-labs/flux-1-schnell")
        async with self._client(timeout=120, headers={"Authorization": f"Bearer {cfg['key']}"}) as c:
            r = await c.post(url, json={"prompt": inp.get("prompt", "")[:2000], "steps": 6})
        r.raise_for_status()
        d = r.json()
        b64 = (d.get("result") or {}).get("image")
        if not b64:
            return f"The image service returned no image: {json.dumps(d.get('errors') or d)[:300]}"
        if save_file is None:
            return "Image created (not saved: no task)."
        name = (inp.get("file_name") or "image").strip()
        return save_file(name if name.lower().endswith(".png") else name + ".png", base64.b64decode(b64))


    async def test(self, sid: str) -> tuple[bool, str]:
        """A tiny free request to prove the key works."""
        if not self.ready(sid):
            return False, "Missing: " + ", ".join(n for n in BY_ID[sid]["needs"] if not self.config(sid).get(n))
        try:
            if sid == "modelscope":
                async with self._client(headers={"Authorization": f"Bearer {self.config(sid)['key']}"}) as c:
                    r = await c.get(f"{MODELSCOPE}/models")
                r.raise_for_status()
                return True, "Works. Qwen-Image will be used for images (Cloudflare as backup)."
            if sid == "cloudflare":
                cfg = self.config(sid)
                async with self._client(headers={"Authorization": f"Bearer {cfg['key']}"}) as c:
                    r = await c.get(f"https://api.cloudflare.com/client/v4/accounts/{cfg['account']}/ai/models/search",
                                    params={"per_page": 1})
                r.raise_for_status()
                return True, "Works. Image generation is ready."
            probe = {"tavily": ("search_web", {"query": "UK VAT registration threshold", "max_results": 1}),
                     "jina": ("read_webpage", {"url": "https://example.com"}),
                     "companies_house": ("uk_company_lookup", {"action": "search", "query": "Tesco"}),
                     "sec_edgar": ("us_company_filings", {"action": "find", "query": "AAPL"})}[sid]
            out = await self.call(*probe)
        except httpx.HTTPStatusError as e:
            return False, f"HTTP {e.response.status_code}: {e.response.text[:200]}"
        except (httpx.TransportError, httpx.TimeoutException) as e:
            return False, f"Could not connect ({type(e).__name__})"
        ok = not out.startswith("Error")
        return ok, ("Works. " + out.splitlines()[0][:120]) if ok else out[:300]
