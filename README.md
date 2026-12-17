# Coldmailer (Powered by Antigravity)

Automated fresher cold-email & same-thread follow-up app driven by Google Sheets and **Antigravity (`agy`)** for all company research, role matching, resume selection, and personalized email writing.

## How It Works

1. You add companies & recipient emails into your Google Sheet.
2. You tick **Send Initial** (or use **Coldmailer → Queue Initial Mail** in the Sheet).
3. The local Python watcher polls the Sheet every few seconds, invokes **Antigravity (`agy`)** to:
   - Figure out what fresher/new-grad roles the company hires for (SDE, ML, AI, Quant, Agentic AI, etc.).
   - Pick the best-fit role and select 1 matching PDF from your 10 configured resumes.
   - Write a short, personalized cold email.
4. The Apps Script bridge sends the email from your Gmail with the selected resume PDF attached and records the Gmail `Thread ID` & `Message ID` in the Sheet.
5. Whenever you tick **Trigger Follow-up** or click your **Follow-up button** on the Sheet, Antigravity writes a short, context-aware follow-up and replies **in the same Gmail thread**.

---

## Setup (5 Minutes)

### 1. Add your 10 resumes
1. Drop your 10 PDF resumes into `resumes/`.
2. Update `resumes.yaml` with the exact filenames, `target_roles`, and 1–2 line summaries.
   *(If the PDF exists in `resumes/`, Coldmailer also extracts a short text excerpt automatically to help Antigravity personalize the email.)*

### 2. Configure `config.yaml`
Fill in `sender` details (name, degree, graduation year, LinkedIn/GitHub/portfolio links) and pick a random `bridge_secret` string.

### 3. Set up the Google Sheet & Apps Script Bridge
1. Open your Google Sheet → **Extensions → Apps Script**.
2. Replace `Code.gs` with the contents of [`apps_script/Code.gs`](apps_script/Code.gs).
3. *(Recommended for guaranteed same-thread Gmail replies)* In the Apps Script left sidebar, click **Services (`+`) → Gmail API → Add** (identifier: `Gmail`).
4. Click **Deploy → New deployment → Web app**:
   - **Execute as**: `Me`
   - **Who has access**: `Anyone`
5. Copy the Web app URL into `config.yaml` under `bridge_url`.
6. Reload your Google Sheet. A **Coldmailer** menu will appear:
   - Run **Coldmailer → Setup / Repair Sheet** (creates headers, checkboxes, formatting).
   - Run **Coldmailer → Set Bridge Secret** and enter the exact `bridge_secret` from `config.yaml`.

### 4. Add a Clickable "Send Follow-up" Button on the Sheet (Optional)
You can either tick the **Trigger Follow-up** checkbox in any row, **OR** add a real button on the Sheet:
1. In Google Sheets: **Insert → Drawing**, draw a button labeled `Send Follow-up`, click **Save and Close**.
2. Click the `⋮` menu on the drawing → **Assign script** → enter `onFollowupButtonClick`.
3. Select any cell in a company's row and click your **Send Follow-up** button!

---

## Running Coldmailer

Check your setup first:
```bash
python3 app.py doctor
```

Test Antigravity role detection + resume choice + email drafting locally without touching the Sheet or sending anything:
```bash
python3 app.py test-think --company "Anthropic" --email "careers@anthropic.com"
```

Start the continuous Sheet watcher + local dashboard (`http://127.0.0.1:8765`):
```bash
python3 app.py run
```

Dry-run mode (writes Antigravity's chosen role, resume, subject & body back to the Sheet without sending Gmail):
```bash
python3 app.py run --dry-run
```
