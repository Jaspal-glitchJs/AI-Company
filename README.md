# AI Company: 101 AI agent employees + control-room dashboard

One Claude-powered AI agent for each of the 100 roles in the *Global Accounting, Financial Services, Marketing & Sales Organisation Blueprint*. Agents across 11 departments do real work, delegate down the org chart, and send finished work to you for approval. A live dashboard shows every agent, its tasks and their status.

## Put it online (free)

See **[DEPLOY.md](DEPLOY.md)** for step-by-step instructions to run it 24/7 for free on **Render + Supabase** (with a cron-job.org keep-awake ping). No card is needed. You get your own HTTPS link and an owner password, and agents keep working when your PC is off. An Oracle Cloud alternative is included.

The app uses a local SQLite file by default. Set `DATABASE_URL` to a Postgres connection string (e.g. Supabase) to store everything there instead.

## Quick start on your own PC (Windows)

1. Install Python 3.11+ (tested on 3.14).
2. Copy `.env.example` to `.env` and add your key from https://console.anthropic.com/settings/keys:
   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```
3. Double-click `run.bat`, or run:
   ```bash
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   .venv\Scripts\python -m uvicorn app.main:app --port 8080
   ```
4. Open http://localhost:8080.

## Using it

- **Talk to your assistant (easiest):** on the Overview page, type what you want in your own words. Short notes, broken English and other languages are all fine.
  1. Your **Owner's Assistant** (agent #101) rewrites it as a clear plan.
  2. It shows you what it understood, what's missing or risky, and its suggestions.
  3. You edit the plan if you like and click **Approve & send to CEO**, or type corrections and it rewrites.
  4. Nothing reaches the CEO until you approve. The CEO then splits the work across the company.

- **Assign work:** click **+ New task**, or open an agent on the **Team** page and use "Assign a task". Give clear instructions: context, audience, format, deadline.
- **Delegation:** managers can hand sub-tasks to anyone below them in the org chart. For example, the CEO asks the CMO, and the CMO asks the Content Marketing Manager. The manager pauses until every delegate has reported back, then combines the results. The **Delegation tree** on a task page shows the whole chain.
- **The CEO decides first:** when an agent sends work for review, asks a question or wants to use one of your apps (send an email, post), the **CEO** handles it. The CEO approves, sends it back with feedback, or answers. You only see what the CEO **escalates**: things that need your facts or your decision, a legal commitment, a filing, or work sent back twice already. **Payments, refunds, transfers and deletions always come to you**, whatever the CEO thinks. Switch this off in **Settings** to review everything yourself.
- **Your inbox:** the Overview page lists only what needs you, with the CEO's note and recommendation.
  - **Needs review:** work the CEO escalated. You **Approve** it or **Send back with feedback**, and the agent revises.
  - **Question for you:** a fact only you know.
- **The 3D office (home page):** every agent is a little person in a 3D office. Drag to turn, scroll to zoom, click a person to see what they're doing, follow them, or give them a task.
  - **Working:** at their desk, typing, with a blue screen.
  - **Talking together:** everyone in the conversation (2 people or 20) walks into a meeting room. Meetings with the CEO use the Boardroom.
  - **Needs you:** standing by the desk, waving ✋, with a red screen.
  - **Free time:** ping-pong, arcade or table football in the game lounge, reading in the library, coffee in the café, or learning at the desk (green screen). This is only animation and costs nothing. Real learning happens in the daily knowledge checks.
  - "Floor plan view" switches back to the flat view.
- **Autopilot:** in **Settings**, switch on recurring duties (`company/duties.json`). Examples: the CEO's Monday business briefing, the CRO's weekly pipeline review, the Bookkeeper's daily checklist, and a weekly KPI plan for every other role. Autopilot is **off** by default.
- **Mix mode (Models page):** the CEO and your assistant stay on Claude, and everyone else uses a free "team model". The CEO checks the team's work. Options:
  - **Gemini free tier (works well):** fast and capable. Google may use free-tier data to improve its products, so keep client statements on Claude.
    - Each free Gemini model has its own small daily allowance (Gemini 2.5 Flash: only 20 requests a day). When one runs out, agents move on to the next free model automatically. When all are used up, tasks wait and carry on by themselves after Google resets the allowance, instead of failing.
    - Keep "Agents working at the same time" at about 2 on the free plan, to stay under the per-minute limit.
  - **Ollama on this PC:** no key and private, but slow and weaker on a laptop without a graphics card.
  - **Groq's free tier does not work for agents:** it allows only 8,000 tokens a minute, which is about one agent step.
- **$0 mode (Settings):** in Mix mode, the CEO and your assistant also use the free team model, so nothing costs money. Client work still uses Claude.
- **Round the clock (Settings):** every agent starts a work session at the daily start time and then again every 2–24 hours. A session isn't started while the previous one is still open, and free-plan limits make tasks wait rather than fail.
- **Free AI Scouts (#102, #103):** two agents in the technology team, working daily.
  - What they do: find and test free AI models, tools and hosting.
  - What they can change: the team model, the Gemini order and how often agents work. Each change needs the **CEO's** approval, not yours. They can only choose free providers whose key is already saved, so a change can never add cost.
  - What they can't do: new sign-ups, keys, installs or payments. For those they write you a step-by-step guide.
- **Learning from approved work:** every task the CEO or you approved becomes an example. When an agent starts similar work, it gets the closest one or two examples, so it learns your firm's style with any model. Use "Don't learn from this" on a task page to remove a bad one. The Models page can download all of them as `.jsonl` training data to fine-tune an open model later.
- **Cost mode (Settings):**
  - **Economy (default):** Haiku 5.5 for everyone, with Sonnet 5.5 for the CEO and your assistant. My rough estimate is under a cent for a typical task.
  - **Balanced:** the blueprint tiers in the table below, for higher quality.
- **Cost control:** a daily spending cap (default $10), the number of agents working at once (default 5), and a turn limit per task. When the cap is reached, agents pause until the next day (UTC) or until you raise it. Each task shows its own tokens and cost.
- **Per-agent settings:** switch an agent's model (opus / sonnet / haiku) or disable it from its page.

## The agents

The table shows **Balanced** mode. In **Economy** mode (the default), every agent runs on `claude-haiku-5-5`, except the CEO and the Owner's Assistant, which run on `claude-sonnet-5-5`.

| Group | Model | Default effort |
|---|---|---|
| Owner's Assistant (#101): rewrites your requests, hands approved plans to the CEO | `claude-sonnet-5-5` | medium |
| 9 executives (CEO, COO, CRO, CMO, CFO, CTO, CRCO, CPO, CAIDO) | `claude-opus-5-5` | high |
| 78 managers & specialists | `claude-sonnet-5-5` | medium |
| 13 high-volume junior roles (SDR, BDR, bookkeeper, AP/AR, tax associate, helpdesk, …) | `claude-haiku-5-5` | low |

Each agent's skills come from four sources:
- **Firm-wide rules:** AI ground rules and universal competencies (blueprint §3, §14).
- **Its role profile:** purpose, responsibilities, technical and soft skills, tools, qualifications, KPIs, specialist playbooks (§10).
- **Department knowledge:** country tax and accounting rules, ICPs, the marketing & sales capability catalogue, operating workflows, the tech stack (§4–§7, §11–§12).
- **Its own memory notes**, which persist across tasks.

Read any agent in `agents/NNN-slug.md`; the index is in `agents/README.md`. To regenerate them after editing `company/roles.json` or `company/knowledge/`:
```bash
.venv\Scripts\python scripts/generate_agents.py
```

## Free tools (Tools page)

| Tool | What agents use it for | Free plan | Who gets it |
|---|---|---|---|
| Tavily | web search (works with any model) | 1,000 searches/month | all departments |
| Jina Reader | read any web page as text | no key needed | all departments |
| UK Companies House | official UK company data, officers, filings | free key | sales, finance, compliance, marketing, execs |
| US SEC EDGAR | US public-company filings and financial facts | free, needs a contact email | same as above |
| ModelScope (Alibaba) | better images with Qwen-Image (sharp text in graphics); used first, Cloudflare is the backup | free daily API allowance (Alibaba Cloud verified account) | marketing, sales, execs |
| Cloudflare Workers AI | image generation (FLUX) | ~100+ images/day | marketing, sales, execs |

**On this PC (free):**
- **FFmpeg:** make animated videos from images + voiceover + captions: every scene moves (zoom in/out, pans) with smooth transitions (Shorts/Reels/TikTok/YouTube/LinkedIn formats); trim, resize, add subtitles, music or voice.
- **Kokoro:** natural English voiceovers (7 US and UK voices, Apache-2.0, runs on an ordinary processor). Put `kokoro-v1.0.int8.onnx` and `voices-v1.0.bin` (from github.com/thewh1teagle/kokoro-onnx releases) in `tools/kokoro/` and `pip install kokoro-onnx`. **Piper** is the fallback.
- **Captions:** speech-to-text through your free Groq key (Whisper). Local whisper.cpp is blocked by this PC's security policy.
- **Tesseract:** OCR for scanned statements and receipt photos.

Install them with `winget install Gyan.FFmpeg` and `winget install UB-Mannheim.TesseractOCR`. Put the Piper voice in `tools/voices/` (`en_US-lessac-medium.onnx` + `.json` from huggingface.co/rhasspy/piper-voices).

Sign up, paste the key on the **Tools** page and click **Save**. The app tests the key straight away. Generated images are saved as files on the task.

## Clients & files (bank statements → Excel)

- **Clients tab:** add each client with country, industry, services and notes (year end, software, special rules). Agents read these on every task for that client.
- **Upload files** on the client's page, in the New task dialog, in the "Tell your assistant" box, or on any task:
  - PDF, CSV, Excel (.xlsx), Word (.docx), text, and images (receipts/invoices; images need a Claude model).
  - Scanned-photo PDFs have no readable text, so ask the bank for a CSV/Excel export instead.
- **Agents read the files and create real ones you download from the task:**
  - Excel workbooks with formulas: categorised transactions, P&L, cash flow, VAT workings.
  - Word documents: reports, letters, proposals.
  - CSV and Markdown files.
- **Exact maths:** agents add up numbers with the `table_totals` tool (computed by the app, never estimated) or with Excel formulas.
- **One-click jobs on a client page:** *Categorise bank statement*, *Monthly P&L*, *Cash flow forecast*, *VAT / sales tax workings*.
- **Access:** delegated work automatically gets the manager's files and the client's files. Agents can't see other clients' files.
- **Storage:** files are kept in the `files/` folder on this PC (or `DATA_DIR/files` on a server). It's ignored by git, and is never uploaded to GitHub.
- **Review:** a qualified person reviews client deliverables before they're sent.

## QuickBooks Online & Xero (Apps page, free)

Agents work in QuickBooks Online and Xero directly through their official APIs. No hub or extra software is needed.
1. Create a free developer account: developer.intuit.com (it includes a free QuickBooks test company with sample data) or developer.xero.com (choose "Web app").
2. Create an app and add the redirect URI shown on the Apps page (`http://localhost:8080/api/oauth/callback`).
3. Paste the Client ID and Client Secret on the Apps page, click **Add**, then **Sign in** and choose the company.

What agents can do:
- **Read** (runs straight away): records through queries, reports (P&L, balance sheet, trial balance, aged debtors and creditors), and company info.
- **Create or change records** (invoices, bills, journals, contacts): waits for approval.
- **Payments, deletions and voids:** always come to you.

Accounting, tax, advisory, internal finance and executive teams get the connection by default.

Desktop tax software (Drake, UltraTax, Lacerte, CCH) has no public API, so agents work with Excel/CSV exports through the Clients page instead.

**Client data stays on Claude:** in Mix mode, a task that is for a client, uses files you uploaded, or can reach QuickBooks/Xero always runs on Claude. It never goes to a free or overseas model tier that may train on data.

## YouTube auto-posting (Apps page, free)

The Video Producer can make an AI animated video every day (AI images, Kokoro voiceover, subtitles, camera motion and transitions) and upload it to your channel through the official YouTube Data API.
1. In console.cloud.google.com create a project and enable **YouTube Data API v3**.
2. Set up the **OAuth consent screen** ("External") and add your Google account as a test user.
3. Create an **OAuth client ID** ("Web application") with the redirect URI shown on the Apps page (e.g. `http://localhost:8080/api/oauth/callback`).
4. On the Apps page paste the Client ID and Secret under **YouTube**, click **Add**, then **Sign in** with the account that owns the channel.
5. In **Settings**, tick **Daily YouTube video** (Autopilot must be on), choose the time, Shorts or normal video, privacy and channel topic.

Safety: reading your channel runs directly; every upload waits for approval (the CEO's, or yours) unless you set `UPLOAD_VIDEO` to **Allowed** for full autopilot. Uploads are marked as AI-made ("altered or synthetic content"), as YouTube requires. Google keeps API uploads **private** until your Cloud project passes its free audit, and allows about 6 uploads a day. Channels of repetitive mass-produced AI videos can lose monetisation, so keep topics useful and varied.

## Connect your apps (Apps page)

Agents can use your real apps (Gmail, Google Drive, QuickBooks, HubSpot, LinkedIn, Facebook, Instagram, TikTok and thousands more) through one hub. **Composio** is recommended: its free plan has about 10,000 tool calls a month. Any MCP hub works, including Zapier.

1. Sign up at composio.dev and connect your apps there.
2. Create an MCP server with the actions you want agents to have. Copy its URL and API key.
3. In the dashboard: **Apps** → paste the URL and key → **Connect**. The app lists every tool and sets safe rules:
   - **Allowed:** reading data (list, search, get) runs straight away.
   - **Needs my approval:** sending, posting, creating, editing, deleting, paying. The task pauses, and an *Approval needed* card in your inbox shows exactly what will happen. You can edit the text first, then **Approve & run** or **Decline**.
   - **Blocked:** never runs. Remote code/shell tools are blocked by default.
4. Choose which departments can use each connection. Defaults:
   - social → Marketing and Executive;
   - accounting → finance teams;
   - CRM → Sales, RevOps and Marketing;
   - email/Drive → everyone.

Platform rules still apply:
- TikTok public posting needs TikTok to approve a developer app.
- Instagram needs a Business account.
- LinkedIn company posts need page-admin rights.

## AI models & API keys (Models page)

Agents can run on **Claude** or on any of these. Save keys on the **Models** page; no file editing needed.

| Provider | Cost |
|---|---|
| Claude (Anthropic) | Paid |
| ChatGPT (OpenAI) | Paid |
| Google Gemini | Free tier |
| NVIDIA NIM | Free credits |
| Groq | Free plan |
| OpenRouter | Free `:free` models |
| Cerebras | Free tier |
| Mistral | Paid |
| DeepSeek | Paid |
| xAI Grok | Paid |
| Together AI | Paid |
| **Ollama** on this PC | Free, no key |
| Any other OpenAI-compatible API | Enter its URL |

- **Save:** paste a key and click **Save**. The app tests it straight away and shows how many models it found. Keys are stored only in this app's local database and only the last 4 characters are ever shown.
- **Choose models:**
  - **Claude Economy**, **Claude Balanced**, or **One model for everyone** (pick a provider, click *Load models*, choose a model).
  - On any agent's page, **Model for this agent** gives that one agent its own model. It overrides the company choice.
- **Good to know:**
  - Web search, adaptive thinking and accurate cost tracking (the daily cap) work with Claude.
  - With other providers, watch spending in their own dashboards.
  - Pick models that support tool/function calling. Very small local models may struggle with complex tasks.

## Keeping agents up to date

- **Web search:** agents can check current laws, rates, thresholds and deadlines on the web while they work, and must cite their sources. It's on by default and costs about $0.01 per search, with at most 3 searches per model call. You can switch it off in Settings.
- **Daily knowledge check:** when Autopilot is on, four agents check for changes every morning (UTC):
  - Chief Risk & Compliance Officer: regulation, privacy, AML
  - Head of Tax: tax rules, rates, deadlines
  - Compliance Manager: AML/KYC, sanctions, professional standards
  - Content Marketing Manager: market, competitors, marketing rules
- **You approve every change:** when they find something, they propose a knowledge update with sources. You can edit it before approving. Once approved, it's added to `company/knowledge/updates.md`, and **all 101 agents** use it from their next task.

Daily schedule with Autopilot on: 5 agents run daily (the 4 above plus the Bookkeeper's checklist), 96 weekly, 3 monthly.

## Free skill playbooks

Each role also gets 1–3 expert playbooks chosen from free open-source skill libraries. These are copied into `company/skills/` with their licences:
- msitarzewski/agency-agents (MIT)
- coreyhaines31/marketingskills (MIT)
- anthropics/knowledge-work-plugins (Apache-2.0)
- anthropics/financial-services (Apache-2.0)
- alirezarezvani/claude-skills (MIT)
- openaccountant/skills (MIT)

`company/skill_map.json` says which role gets which playbook. To refresh them from the latest versions of the repos:
```bash
git clone --depth 1 https://github.com/<owner>/<repo>.git .vendor/<owner>_<repo>
.venv\Scripts\python scripts/import_skills.py
.venv\Scripts\python scripts/generate_agents.py
```

## Safety rules built in

- **Login:** when `OWNER_PASSWORD` is set (always set it online), every page and API call requires signing in. Sessions last 14 days, and 5 wrong passwords lock sign-in for 5 minutes.

- Agents **cannot** send email, post publicly, file returns, move money or touch client systems. Everything they produce is a draft inside this app.
- Client-facing, financial, filing, legal and public output must go through **submit_for_review**. The CEO reviews it on your behalf (or you do, if you switch that off), and anything legally binding, filed with an authority or involving money goes to you.
- Agents can only delegate within their own reporting line, with at most 8 delegations per task.
- Your API key lives only in `.env`, which is git-ignored.
- Laws and thresholds change. Agents are told to flag anything that needs confirming by a locally licensed professional.

## How it runs on its own

The app runs on your computer while `run.bat` is open. Two loops run inside it:

- **Worker (every second):** it takes queued tasks and gives each to its agent, running up to 5 at a time. The agent works until it finishes, delegates, asks you something, or sends work for your review. When delegates finish, their manager is woken up automatically with the results.
- **Scheduler (every minute, only when Autopilot is ON):** at each duty's set time it creates that duty's task. Examples: the CEO's Monday briefing, the Bookkeeper's daily checklist, a weekly plan for every role. The worker then runs it like any other task.

Only three things wait for you: approving briefs and deliverables, answering questions, and the daily spending cap. If you close the window or turn the PC off, everything pauses. Tasks are saved in `company.db` and continue the next time you start it. To keep it running all the time, start `run.bat` when Windows starts, or run it on an always-on PC or server.

## Project layout

```
app/          FastAPI server, agent runtime (Claude tool-use loop), worker, scheduler, SQLite storage
company/      roles.json (101 roles), duties.json (recurring duties), knowledge/ (shared skill files)
agents/       one generated profile + system prompt per AI employee
dashboard/    the web dashboard (no build step)
tests/        pytest suite using a fake Claude client (no API cost)
```

Run the tests:
```bash
.venv\Scripts\python -m pytest -q
```

## Extending

To connect real systems (HubSpot, QuickBooks/Xero, email), add a tool to `TOOLS` in `app/runtime.py` and handle it in `Runtime._execute`. Keep anything with outside effects behind human approval.
