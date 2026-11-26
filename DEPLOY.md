# Put your AI Company online for free (Oracle Cloud Always Free)

When you're done, you'll have a private website, e.g. `https://129-146-12-34.sslip.io`, that you can open from any phone or computer. It's protected by your owner password, and your agents keep working 24/7 even when your laptop is off.

**Why Oracle:** in November 2026 it was the only free host found that stays on all the time *and* keeps your data between restarts. The others either fall asleep (which stops your agents) or have no free disk.

**Before you start:**
- About 30–45 minutes.
- A credit/debit card and a phone number. Oracle uses them only to check your identity and does not charge you while you stay on Always Free resources.
- Your Anthropic API key.

---

## Step 1: Create your free Oracle account
1. Go to **https://www.oracle.com/cloud/free/** and click **Start for free**.
2. Fill in your details.
3. Pick a **Home Region** near you. You can't change it later, and free servers only run there.
4. Finish the card and phone verification. Wait for the "account ready" email.

## Step 2: Create the server
1. Sign in to the Oracle Cloud console. Open the menu ☰ → **Compute** → **Instances** → **Create instance**.
2. **Name:** `ai-company`.
3. **Image:** click *Edit* → **Change image** → **Ubuntu** → **Canonical Ubuntu 24.04**.
4. **Shape:** click *Change shape* → **Ampere** → **VM.Standard.A1.Flex**, with **1 OCPU** and **6 GB memory**. Both show the "Always Free eligible" label.
   - If it says "out of capacity", try again later or pick **VM.Standard.E2.1.Micro** (AMD, also free). That one is fine too.
5. **SSH keys:** choose **Generate a key pair for me** → click **Save private key**. Keep this file safe; it's your key to the server.
6. Click **Create**. When the status turns green (RUNNING), copy the **Public IP address**.

## Step 3: Open the web ports
1. On the instance page, click the **Subnet** link → **Security Lists** → **Default Security List** → **Add Ingress Rules**.
2. Add one rule:
   - Source CIDR `0.0.0.0/0`
   - IP Protocol `TCP`
   - Destination Port Range `80,443`
3. Click **Add Ingress Rules**.

## Step 4: Connect to the server
On Windows, open **Terminal** (or PowerShell) and run the command below. Replace the key file name with your downloaded file, and `YOUR_IP` with the Public IP:
```bash
ssh -i "$HOME\Downloads\ssh-key-2026-11-27.key" ubuntu@YOUR_IP
```
Type `yes` if it asks about the fingerprint.

If Windows complains that the key's permissions are "too open", run this once and then try again:
```bash
icacls "$HOME\Downloads\ssh-key-2026-11-27.key" /inheritance:r /grant:r "$($env:USERNAME):R"
```

## Step 5: Install the AI Company (one command)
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

## Step 6: Open your dashboard
Open the printed `https://…` link, sign in with your username and password, and you're online. 🎉
Bookmark it on your phone.

---

## Everyday use
- **Update to the newest version:** connect (Step 4) and run the Step 5 command again. Your data and settings are kept.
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

## Things to know
- **Idle servers:** Oracle may reclaim a free server it considers idle, meaning CPU, network and memory all under 20% for 7 days. Two things lower the risk:
  - turning on Autopilot so agents work every day;
  - upgrading the account to **Pay-As-You-Go** in Billing. It stays free as long as you only use Always Free resources, and many users report it stops reclamation. Oracle's docs don't confirm this.

  Keep a backup of `data/` either way.
- **Costs:** the server is free. Claude usage is billed by Anthropic and limited by the **daily spending cap** in Settings.
- **Security:** only you can sign in. After 5 wrong passwords in a row, sign-in locks for 5 minutes. HTTPS is set up automatically.

## If Oracle doesn't work for you
Easiest alternative: **Render's free plan + a free Turso database + a free "pinger" that keeps it awake**.
- No server to manage, but the code needs a small database change first.
- If the pinger ever fails, the agents pause until someone opens the site.

Ask and it can be set up.
