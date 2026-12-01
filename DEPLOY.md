# Put your AI Company online for free (Render + Supabase + pinger)

When you're done, you'll have a private website, e.g. `https://ai-company.onrender.com`, that you can open from any phone or computer. It's protected by your owner password, and your agents keep working 24/7 even when your laptop is off.

**How it works**
- **Render** runs the app from your GitHub repo, with a free HTTPS link.
- **Supabase** stores all the data, in a free Postgres database.
- **cron-job.org** opens the site every 10 minutes, so Render's free plan never falls asleep and the agents keep running.

**Before you start:** about 20 minutes and your GitHub account. No credit card is needed. An Anthropic API key is optional; leave it empty for the free $0 setup.

---

## Step 1: Create the database (Supabase)
1. Go to **https://supabase.com** → **Start your project** → sign up. "Continue with GitHub" is easiest.
2. Click **New project**:
   - **Name:** `ai-company`
   - **Database password:** click *Generate a password* and **save it somewhere safe**. You'll need it in a moment.
   - **Region:** choose one near you, and remember it. Choose the same area on Render, e.g. *Central EU (Frankfurt)* on both, or *West US (Oregon)* on both.
3. Click **Create new project** and wait about 2 minutes.
4. Click **Connect** at the top → **Connection String** tab → under **Session pooler**, copy the URI. It looks like:
   `postgresql://postgres.abcdefgh:[YOUR-PASSWORD]@aws-0-eu-central-1.pooler.supabase.com:5432/postgres`
5. Replace `[YOUR-PASSWORD]` (including the brackets) with the password you saved. This full line is your **DATABASE_URL**. Keep it private: it unlocks your data.

Use the **Session pooler** string, not "Direct connection". Render needs it.

## Step 2: Put the app online (Render)
1. Go to **https://render.com** → **Get Started** → **Sign up with GitHub**. Allow access to the **AI-Company** repository.
2. In the dashboard click **New +** → **Blueprint**, then pick **Jaspal-glitchJs/AI-Company**.
3. Render reads the repo's `render.yaml` and shows a form. Fill in the three secrets:

   | Field | What to enter |
   |---|---|
   | `ANTHROPIC_API_KEY` | optional: your key (`sk-ant-...`), or leave empty for $0 mode |
   | `OWNER_PASSWORD` | the password you'll use to sign in (at least 10 characters) |
   | `DATABASE_URL` | the full line from Step 1.5 |

   If Render asks for a region, pick the one closest to your Supabase region.
4. Click **Apply** / **Deploy Blueprint**. The first build takes about 3–5 minutes.
5. When it says **Live**, click your service and copy its URL at the top, e.g. `https://ai-company.onrender.com`.

## Step 3: Keep it awake (cron-job.org)
1. Go to **https://cron-job.org** → **Sign up** (free) and confirm your email.
2. **Create cronjob**:
   - **Title:** `AI Company keep-awake`
   - **URL:** your Render URL plus `/healthz`, e.g. `https://ai-company.onrender.com/healthz`
   - **Schedule:** every **10 minutes**
3. Save. Its history should start showing successful runs ("200 OK").

## Step 3b: Copy your company from your PC (optional, recommended)
This brings your agents' work, settings, saved free keys (Gemini and others), clients and files online.
1. In the project folder on your PC, open the file `.env` (create it if missing) and add a line `DATABASE_URL=` followed by the line from Step 1.5. Save it.
2. Run:
   ```bash
   .venv\Scripts\python scripts\copy_to_online.py
   ```
3. In Render, click **Manual Deploy → Restart service**.

## Step 4: Open your dashboard
Open your Render URL. Sign in with username **owner** and the `OWNER_PASSWORD` you chose. You're online. 🎉

---

## Everyday use
- **Updates:** every time new code is pushed to GitHub, Render redeploys automatically. Your data is safe in Supabase.
- **Logs:** Render dashboard → your service → **Logs**.
- **Change your password or API key:** Render → your service → **Environment** → edit → **Save changes**. Render restarts the app.
- **See your data:** Supabase → **Table Editor** (tables `tasks`, `agents`, `knowledge_updates`, …).

## Things to know
- **Render free plan:**
  - 750 hours a month, which is enough for this one service to run all month.
  - If the pinger stops, the app sleeps after 15 idle minutes and agents pause. Opening the site wakes it in about a minute.
  - Each restart or redeploy briefly interrupts running agents; their tasks resume automatically.
- **Supabase free plan:**
  - 500 MB database.
  - A project with no activity for 7 days is paused. The agents use the database all day, so this shouldn't happen while the pinger runs, but I couldn't confirm Supabase's exact rule. If it ever pauses, click **Restore** in Supabase.
- **Costs:** hosting is free. Claude usage is billed by Anthropic and limited by the **daily spending cap** in Settings.
- **Security:** only you can sign in, and 5 wrong passwords in a row lock sign-in for 5 minutes. Never share your `DATABASE_URL` or API key.

---

## Alternative: Oracle Cloud Always Free server
This is a real 24/7 server with its own disk, so it needs no pinger or Supabase. It's more setup and needs a card for identity checks.


### O1: Create your free Oracle account
1. Go to **https://www.oracle.com/cloud/free/** and click **Start for free**.
2. Fill in your details.
3. Pick a **Home Region** near you. You can't change it later, and free servers only run there.
4. Finish the card and phone verification. Wait for the "account ready" email.

### O2: Create the server
1. Sign in to the Oracle Cloud console. Open the menu ☰ → **Compute** → **Instances** → **Create instance**.
2. **Name:** `ai-company`.
3. **Image:** click *Edit* → **Change image** → **Ubuntu** → **Canonical Ubuntu 24.04**.
4. **Shape:** click *Change shape* → **Ampere** → **VM.Standard.A1.Flex**, with **4 OCPU** and **24 GB memory**. That's the whole Always Free allowance, enough for video, voices and, later, a free unlimited local AI model. Both show the "Always Free eligible" label. If 4/24 is refused, try 2 OCPU / 12 GB.
   - If it says "out of capacity", try again later or pick **VM.Standard.E2.1.Micro** (AMD, also free). That one is fine too.
5. **SSH keys:** choose **Generate a key pair for me** → click **Save private key**. Keep this file safe; it's your key to the server.
6. Click **Create**. When the status turns green (RUNNING), copy the **Public IP address**.

### O3: Open the web ports
1. On the instance page, click the **Subnet** link → **Security Lists** → **Default Security List** → **Add Ingress Rules**.
2. Add one rule:
   - Source CIDR `0.0.0.0/0`
   - IP Protocol `TCP`
   - Destination Port Range `80,443`
3. Click **Add Ingress Rules**.

### O4: Connect to the server
On Windows, open **Terminal** (or PowerShell) and run the command below. Replace the key file name with your downloaded file, and `YOUR_IP` with the Public IP:
```bash
ssh -i "$HOME\Downloads\ssh-key-2026-11-27.key" ubuntu@YOUR_IP
```
Type `yes` if it asks about the fingerprint.

If Windows complains that the key's permissions are "too open", run this once and then try again:
```bash
icacls "$HOME\Downloads\ssh-key-2026-11-27.key" /inheritance:r /grant:r "$($env:USERNAME):R"
```

### O5: Install the AI Company (one command)
On the server, paste:
```bash
curl -fsSL https://raw.githubusercontent.com/Jaspal-glitchJs/AI-Company/main/deploy/install.sh | bash
```
It asks four questions:
1. **Web address:** press Enter to accept the free `…sslip.io` address. If you own a domain, you can type it instead.
2. **Anthropic API key**
3. **Owner username** (Enter for `owner`)
4. **Owner password:** at least 10 characters. It isn't shown while you type.

The first install takes about 5 minutes. At the end it prints your link.

### O6: Open your dashboard
Open the printed `https://…` link, sign in with your username and password, and you're online. 🎉
Bookmark it on your phone.

---

### Everyday use (Oracle)
- **Update to the newest version:** connect (O4) and run the O5 command again. Your data and settings are kept.
- **See what's happening:**
  ```bash
  cd ~/AI-Company && sudo docker compose -f deploy/docker-compose.yml logs -f app
  ```
  Press Ctrl+C to stop watching.
- **Restart:**
  ```bash
  cd ~/AI-Company && sudo docker compose -f deploy/docker-compose.yml restart
  ```
- **Change your password or API key:**
  ```bash
  nano ~/AI-Company/.env
  ```
  Edit the file, save with Ctrl+O then Enter, exit with Ctrl+X, then restart.
- **Your data:** everything lives in `~/AI-Company/data/`, which is the database and the approved knowledge updates. Copy that folder somewhere safe now and then as a backup.

### Things to know (Oracle)
- **Idle servers:** Oracle may reclaim a free server it considers idle, meaning CPU, network and memory all under 20% for 7 days. Two things lower the risk:
  - turning on Autopilot so agents work every day;
  - upgrading the account to **Pay-As-You-Go** in Billing. It stays free as long as you only use Always Free resources, and many users report it stops reclamation. Oracle's docs don't confirm this.

  Keep a backup of `data/` either way.
- **Costs:** the server is free. Claude usage is billed by Anthropic and limited by the **daily spending cap** in Settings.
- **Security:** only you can sign in. After 5 wrong passwords in a row, sign-in locks for 5 minutes. HTTPS is set up automatically.
