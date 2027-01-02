# HEAR ME OUT — Flask + SQLite

**Your Concern, Our Commitment.** This is a separate local version of the existing HEAR ME OUT project. The welcome video, landing layout, loader and complete CSS are unchanged. The existing JavaScript uses real Flask fetch requests for signup, login, submission and tracking (no localStorage credentials or complaints).

## Run on Windows

Install Python 3.10 or newer, then open the extracted folder in VS Code. In PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open **http://127.0.0.1:5000** in your browser. Alternatively double-click `start.bat` (it creates the virtual environment, installs Flask and starts the server). Don't open index.html directly or use Live Server: the frontend needs Flask. Keep the terminal open; Ctrl+C stops the server.

Use a fictional @ksrce.ac.in address and a unique test password (8–128 characters). No signup OTP. The current UI shows a password recovery link, but real recovery is unavailable until a verified email provider is configured.

## Database

On first start, Flask creates `instance/hearmeout.db` (SQLite) and `uploads/` automatically. The session-signing key is stored locally in `instance/.session_key`. Do not commit these directories or any real account data. The included .gitignore excludes them.

- users: id, mail (unique), name, category, password_hash.
- complaints: the requested columns, plus owner_id (identified only), priority, routing, timestamps, history and feedback to preserve prior demo features.
- Anonymous rows enforce NULL name, reg_no and owner_id. The reference is a random 16-character hexadecimal identifier after GRV- (longer than a four-digit code to reduce guessability).
- Proof uploads use FormData, a random server filename, permitted extensions and a 10 MB request limit. The uploads folder is not publicly served.

## Endpoints

| Method | Route | Purpose |
| --- | --- | --- |
| POST | /api/signup | JSON: mail, name, category, password; hash with Werkzeug |
| POST | /api/login | JSON: mail, category, password; authenticated Flask session |
| POST | /api/logout | Clear session |
| POST | /api/complaints | multipart/form-data: type, category, reporting_mode, title, description, reg_no (identified) or dept and year (anonymous), priority, proof (file) |
| GET | /api/complaints/<ref_no> | Status, date, type, category and title; authorized full ticket view; 404 if not found |
| GET | /api/workspace | Own identified tickets and anonymous references in this session |
| POST | /api/tickets/action | Existing simulated review, feedback, messaging, withdrawal and deletion |
| GET | /api/insights | Private workspace aggregate analytics; optional days=all/7/30/90 and type=all/common/department |
| GET | /api/insights/export | Download the same filtered aggregate metrics as CSV |

Review simulation operates only on reports accessible in the current login workspace, not a college-wide staff inbox. Anonymous references must be kept securely; they act as recovery capabilities. Signing out removes anonymous reference history from the session, but the reference can be looked up again. Uploaded files can contain identifying details; use only fictional examples.

## Workspace insights

Open **Insights** from the portal navigation. Filter by submission date (rolling UTC periods) or complaint type and download the aggregated data as CSV for spreadsheet analysis. Counts cover only tickets accessible in the signed-in workspace, including anonymous references looked up in the current session. No individual references, names, descriptions, messages or evidence are exported.

Resolution rate = resolved / non-withdrawn reports. Average resolution time is measured from submission to the latest recorded status transition of currently resolved reports with usable history. Overdue awaiting review counts active reports still in Submitted status after the review deadline. Monthly submission counts use UTC. Missing rates, timing or feedback averages are shown as unavailable rather than zero.

## Test

```powershell
.\.venv\Scripts\python.exe -m unittest -v test_app
```

## Production limitations

This is a local demonstration, not a college-approved service. Institutional domain format validation is not actual mailbox verification, and signup roles are self-selected. Do not collect actual grievances, staff accusations, student identity details or real evidence until genuine institutional SSO, role authorization, retention policy, malware screening, HTTPS and secure deployment are configured. Escalation is evaluated on request, and notifications are in-app only. Existing Cloudflare D1 or browser-storage records are not imported. The original hosted Site remains unchanged.
