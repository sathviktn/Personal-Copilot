# Demo: Gmail bill reminders, end to end
> Last Updated: 2026-12-03
> Status: Not yet run; tracked in [#153](https://github.com/sathviktn/personal-copilot/issues/153). Run before the Gmail integration loses its experimental label.

## What this proves

The automated tests cover every piece of the proactive layer with fakes: a fake Gmail connector, a stubbed model, an injected clock. This walkthrough is the one check they cannot do: the whole path against the **real Gmail API** and the **real local model**.

```text
test inbox → Connect → Sync now → reminder in Upcoming → remind_at = 09:00 Melbourne the day before
           → Open in Gmail → Done / Snooze → Disconnect & delete → zero rows left
```

It takes about 30 minutes the first time (20 of them in Google Cloud) and about 10 after that. Background reading: [architecture](architecture.md#proactive-layer-phase-3--m5), [connector notes](connectors.md#gmail-connector-phase-3--m5--read-only-disabled-by-default), [API](api.md#gmail-endpoints-phase-3-proactive-layer--disabled-by-default).

## Before you start

- **Use a test Gmail account**, not your real inbox. The first sync reads every message from the lookback window, so a dedicated account seeded only with the synthetic bills below keeps real mail out of the demo entirely. Any free Gmail account works.
- **Sign in to that account in a browser profile where it is the only Google account.** The *Open in Gmail* link targets the first signed-in account (`/mail/u/0/`); with several accounts signed in it can open the wrong mailbox.
- Ollama is running on the host with `qwen3.5:9b` pulled (`ollama list`), and Docker is running.
- Use the **host dev servers** (`make dev-be`, `make dev-fe`), not the Compose build. The OAuth flow relies on a cookie that the Vite dev proxy makes same-origin; the Compose build has not been verified for it.
- Open the app as `http://localhost:5175`, **not** `http://127.0.0.1:5175`. The OAuth cookie is tied to the host name and Google redirects to `localhost`.
- The dates in the sample emails assume you run this **on or before 15 December 2026**. If you run it later, see [Shifting the dates](#shifting-the-dates).

## 0. Confirm Gmail is off by default

Do this before changing any setting, with the backend running on a default configuration.

```bash
curl -i http://localhost:8000/gmail/status
```

**Expect:** `HTTP/1.1 404 Not Found` and `{"detail":"Gmail integration is disabled"}`. In the app, **Settings → Integrations → Gmail** reads "Gmail is off. Set `GMAIL_ENABLED=true` in the backend environment and restart it to connect." and shows no buttons.

Why it matters: this is the "disabled by default" promise. No Gmail route exists and no Google call is possible until you opt in.

## 1. Google Cloud setup (one time)

Google's console wording changes from time to time; the four things that must end up true are in bold.

1. Go to <https://console.cloud.google.com/>, signed in with any Google account you control, and create a project (for example `personal-copilot-dev`), or reuse the one you made for Google Drive.
2. **Enable the Gmail API.** *APIs & Services → Library*, search "Gmail API", click **Enable**.
3. **Configure the OAuth consent screen in Testing status.** *APIs & Services → OAuth consent screen* (newer consoles call this area *Google Auth Platform*, with *Branding*, *Audience* and *Data Access* pages):
   - User type: **External**.
   - App name: anything, for example `Personal Copilot (local)`. Support and developer email: yours.
   - Publishing status: leave it at **Testing**. Do **not** click *Publish app*.
   - **Test users: add the test Gmail address** from "Before you start", and nobody else.
   - **Scopes: add exactly one**, `https://www.googleapis.com/auth/gmail.readonly` (listed as "View your email messages and settings", under restricted scopes).
4. **Create the OAuth client.** *APIs & Services → Credentials → Create credentials → OAuth client ID*:
   - Application type: **Web application**.
   - **Authorised redirect URIs: add `http://localhost:8000/gmail/auth/callback`** exactly (http, not https; no trailing slash).
   - Click **Create** and keep the client ID and client secret for the next step.

Why Testing status: it avoids Google's verification process for a restricted scope. The cost is that Google expires the refresh token after 7 days, which the app handles as a **Reconnect Gmail** prompt.

## 2. Configure and start

1. In the repo-root `.env` (never committed), set:

   ```env
   GMAIL_ENABLED=true
   GOOGLE_CLIENT_ID=<client id from step 1.4>
   GOOGLE_CLIENT_SECRET=<client secret from step 1.4>
   GMAIL_REDIRECT_URI=http://localhost:8000/gmail/auth/callback
   GMAIL_TOKEN_PATH=.local/gmail-token.json
   # Demo only: read 2 days of mail instead of 60 so the first sync is quick.
   GMAIL_INITIAL_LOOKBACK_DAYS=2
   ```

   Leave `REMINDER_LEAD_DAYS=1`, `REMINDER_TIME_OF_DAY=09:00` and `REMINDER_TIMEZONE=Australia/Melbourne` at their defaults; step 6 checks them.

2. Start the stack in three terminals:

   ```bash
   make dev-postgres
   ```

   ```bash
   make dev-be
   ```

   ```bash
   make dev-fe
   ```

   `make dev-be` lints and runs the test suite before it starts the server, so allow a couple of minutes.

3. Check the flag took effect:

   ```bash
   curl -s http://localhost:8000/gmail/status
   ```

   **Expect:** `200` with `"connected": false, "reason": "not_connected"`.

   A sync with nothing connected is refused rather than recorded as a failure, and the poll loop that started with the backend wrote nothing:

   ```bash
   curl -i -X POST http://localhost:8000/gmail/sync
   ```

   ```bash
   docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml exec postgres psql -U copilot -d copilot -c "SELECT count(*) AS sync_rows FROM gmail_sync_state;"
   ```

   **Expect:** `HTTP/1.1 409 Conflict` with `{"detail":"Gmail is not connected"}`, and `sync_rows = 0`.

4. Open <http://localhost:5175> → **Settings → Integrations → Gmail**.

   **Expect:** Connection "Not connected", Last sync "Never", a **Connect Gmail** button, and **no** "Last sync failed" line.

## 3. Seed the test inbox

From the test account, send the following emails **to itself** (compose, paste, send; plain text is fine). They are the project's synthetic fixtures from `backend/tests/eval/fixtures/emails/`; every payee is fictional.

Because you are the sender, the *From* address will be a `gmail.com` address rather than the fixture's biller address. That is fine for A, B, C and E, and it is exactly what makes D ambiguous.

### Email A — a normal bill (expect: Upcoming)

Subject:

```text
Your Southbank Energy bill is ready — $184.20 due 18 Dec 2026
```

Body:

```text
Hi Jordan,

Your electricity bill for 12 Harbourline Lane, Docklands VIC 3008 is ready.

Billing period: 1 Sep 2026 – 30 Nov 2026
Account number: 4471-220-918

Total amount due: $184.20
Due date: 18 December 2026

Pay online at southbankenergy.example.com.au/pay or via BPAY (Biller code 99001, Ref 4471220918).

Thanks,
Southbank Energy
```

### Email B — autopay (expect: Upcoming, with an "autopay" badge)

Subject:

```text
Harbournet — your bill will be direct debited on 20 December
```

Body:

```text
Hi Alex,

Your Harbournet nbn bill is ready.

Amount: $89.99
This amount will be direct debited from your nominated account on 20 December 2026.

No action is needed. Make sure funds are available to avoid a dishonour fee.

Harbournet
```

### Email C — low confidence: no due date (expect: Needs your check)

Subject:

```text
Invoice for lawn service — 1 December
```

Body:

```text
Hi Casey,

Thanks for having us around today.

Lawn mowing and edging: $95.00
Total: $95.00
Payable on receipt — bank details below.

Garden Rescue
```

### Email D — low confidence: ambiguous date (expect: Needs your check)

`01/02/2027` is 1 February read day-first and 2 January read month-first. The sender is not an Australian (`.au`) address, so the validators refuse to trust either reading on their own.

Subject:

```text
Pixelforge invoice — payment due 01/02/2027
```

Body:

```text
Invoice PF-5590

Design retainer — December
Amount due: $450.00
Payment due: 01/02/2027

Pixelforge Studio
```

### Email E — marketing, not a bill (expect: nothing)

Subject:

```text
$99 headphones — sale ends Friday!
```

Body:

```text
Don't miss out!

Noise-cancelling headphones now $99 (was $199).
Offer ends Friday 5 December 2026.

Shop now at gadgetgrove.example.com.au

Unsubscribe
```

### Optional Email F — due tomorrow (expect: Due, immediately)

Same shape as a normal bill, but replace `<TOMORROW>` with tomorrow's date written out in full (for example `4 December 2026`). Its reminder time is 09:00 *today*, so if it is already past 09:00 in Melbourne the reminder is `due` the moment it is planned.

Subject:

```text
Yarraflow Water — quarterly account now available
```

Body:

```text
Your Yarraflow Water account for 7/88 Tramline Street, Brunswick VIC 3056 is now available.

Previous balance: $0.00
This quarter's charges: $312.55
Amount payable: $312.55 by <TOMORROW>.

Pay by BPAY, credit card or at any post office.

Yarraflow Water
```

### Shifting the dates

If today is after 15 December 2026, edit the dates before sending so each due date is at least two days ahead:

- A: a date about 10 days from today, written like `18 December 2026`, in both the subject and the body.
- B: a date about 12 days from today, same style.
- D: any numeric date where day and month are both 12 or less and differ (so both readings are real dates), **more than 30 days** and less than a year ahead (step 7 uses it to show the *Later* group).

The expected `remind_at` values in step 6 change with them; the rule there tells you what to expect.

## 4. Connect

1. In **Settings → Integrations → Gmail**, click **Connect Gmail**. A new tab opens on Google.
2. Choose the test account. Google shows "Google hasn't verified this app": that is the Testing status from step 1. Click **Continue**.
3. On the permission screen the only item is **View your email messages and settings**. Allow it.

   **Expect:** no mention of sending, deleting or managing mail. If you see any, stop: the scope is wrong.

4. Google redirects to `localhost:8000` and the tab shows raw JSON:

   ```json
   {"status":"authenticated","token_saved":true,"token_path":".local/gmail-token.json"}
   ```

   Note what is *not* there: no access token and no refresh token. Close the tab.

5. Back in the app tab the card refreshes when the window regains focus.

   **Expect:** Connection "Connected", a **Sync now** button and a **Disconnect & delete Gmail data** button.

6. Check the token file is private:

   ```bash
   ls -l backend/.local/gmail-token.json
   ```

   **Expect:** permissions `-rw-------` (owner read/write only).

## 5. Sync now → reminders appear

1. Click **Sync now**.

   **Expect:** a toast "Gmail sync started" and the button changes to "Syncing…". This first run is a full sync of the lookback window. Each bill candidate costs one local model call (roughly 5 to 20 seconds each), so allow up to two minutes. The card re-checks status every 30 seconds, so the button can lag a little behind the real finish.

2. When it finishes, Last sync shows the current time and there is no "Last sync failed" line.

3. Click **Upcoming** in the left sidebar. The panel refreshes every 60 seconds; reload the page if you do not want to wait.

   **Expect:**

   | Group | Item | What to look for |
   |---|---|---|
   | Upcoming | Southbank Energy, AUD 184.20, due 18 Dec 2026 | Evidence quote containing "Total amount due: $184.20" and "Due date: 18 December 2026"; your address as sender; the subject line |
   | Upcoming | Harbournet, AUD 89.99, due 20 Dec 2026 | An **autopay** badge |
   | Needs your check | Garden Rescue, AUD 95.00 | No real due date (the date shown is the day the email arrived); Confirm / Edit / Dismiss, and no Snooze |
   | Needs your check | Pixelforge Studio, AUD 450.00, due 1 Feb 2027 | Day-first reading stored; held for review because the date is ambiguous |
   | Due (only if you sent F) | Yarraflow Water, AUD 312.55 | Listed under Due; the sidebar's Upcoming button shows a count |
   | — | Gadget Grove headphones | **Absent.** The pre-filter rejected it without calling the model |

   The sidebar badge counts *Due* plus *Needs your check*.

   A local 14B model is not perfectly repeatable across different inputs. If a payee is worded slightly differently, or an item you expected under Upcoming sits in Needs your check, note it in the PR; that is useful evidence, not a failed demo. What must **not** happen is a reminder for Email E, or a wrong amount or date shown as confident.

4. Confirm nothing but facts was stored. The word "BPAY" is in Email A's body but not in its evidence quote:

   ```bash
   docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml exec postgres psql -U copilot -d copilot -c "SELECT payee, amount, due_date, confidence, left(evidence, 60) AS evidence FROM email_facts ORDER BY created_at;"
   ```

   ```bash
   docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml exec postgres psql -U copilot -d copilot -c "SELECT count(*) AS rows_mentioning_bpay FROM email_facts WHERE evidence ILIKE '%BPAY%' OR subject ILIKE '%BPAY%';"
   ```

   **Expect:** one row per bill in the first query (four, or five with F; none for E) and `0` in the second. Also scroll the `make dev-be` terminal: log lines name message ids and counts, never email text.

## 6. Check `remind_at` is 09:00 Melbourne, the day before

The panel shows the due date, not the reminder instant, so read it from the database:

```bash
docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml exec postgres psql -U copilot -d copilot -c "SELECT title, state, due_date, remind_at AS remind_at_utc, remind_at AT TIME ZONE 'Australia/Melbourne' AS remind_at_melbourne FROM reminders ORDER BY remind_at;"
```

**Expect** (with the unshifted dates):

| Reminder | `state` | `due_date` | `remind_at_utc` | `remind_at_melbourne` |
|---|---|---|---|---|
| Southbank Energy | `scheduled` | 2026-12-18 | 2026-12-16 22:00:00+00 | 2026-12-17 09:00:00 |
| Harbournet | `scheduled` | 2026-12-20 | 2026-12-18 22:00:00+00 | 2026-12-19 09:00:00 |
| Pixelforge Studio | `needs_review` | 2027-02-01 | 2027-01-30 22:00:00+00 | 2027-01-31 09:00:00 |
| Garden Rescue | `needs_review` | the arrival date | the time it was planned | — (placeholder; it has no due date) |

The rule to check any row: `remind_at_melbourne` is **09:00:00 on the day before `due_date`**. In UTC that is 22:00 two calendar days before the due date while Melbourne is on daylight saving (AEDT, UTC+11, early October to early April) and 23:00 the rest of the year (AEST, UTC+10). The same values are in the API:

```bash
curl -s http://localhost:8000/reminders | python3 -m json.tool
```

## 7. Open in Gmail, Done, Snooze, review

1. **Open in Gmail.** On the Southbank Energy item click **Open in Gmail**.

   **Expect:** a new tab showing Email A in the test account. (If it opens another mailbox or "conversation not found", the test account is not the browser's first signed-in Google account; see "Before you start". The citation on the card is still correct.)

2. **Snooze.** On Southbank Energy click **Snooze 1 day**.

   **Expect:** it stays under Upcoming. `curl -s "http://localhost:8000/reminders?state=snoozed"` returns it with `snooze_until` about 24 hours ahead. The scheduler will move it to Due at that time.

3. **Done.** On Harbournet click **Done**.

   **Expect:** it leaves the panel. `curl -s "http://localhost:8000/reminders?state=done"` returns it.

4. **Confirm needs a due date.** On Garden Rescue click **Confirm**.

   **Expect:** an error toast, "Cannot confirm a reminder without a due date; set one with action 'edit' first". Nothing changes.

5. **Edit, then confirm.** On Garden Rescue click **Edit**, set a due date about a week ahead, save, then click **Confirm**.

   **Expect:** it moves from Needs your check to Upcoming, and re-running the step 6 query shows `scheduled` with `remind_at_melbourne` at 09:00 the day before the date you chose.

6. **Later group.** On Pixelforge Studio click **Confirm**.

   **Expect:** it leaves *Needs your check* and appears in a collapsed **Later (1)** section at the bottom of the panel, because its due date (1 Feb 2027) is more than 30 days away. Click **Later (1)** to expand it: the item has the same Done / Snooze 1 day / Dismiss buttons as *Upcoming*. It would move up to Upcoming as the date approaches.

7. **Dismiss.** In the expanded Later section, click **Dismiss** on Pixelforge Studio.

   **Expect:** it leaves the panel, the Later section disappears (an empty Later renders nothing) and the sidebar count drops.

8. *Optional, dedupe.* Send yourself a second email about the same bill, click **Sync now**, and check there is still exactly one Southbank Energy reminder:

   Subject:

   ```text
   Reminder: your Southbank Energy bill of $184.20 is due soon
   ```

   Body:

   ```text
   Hi Jordan,

   Just a friendly reminder that your electricity bill of $184.20 (account 4471-220-918) is due on 18 December 2026.

   If you have already paid, please ignore this email.

   Southbank Energy
   ```

   **Expect:** `email_facts` gains a row, `reminders` does not, and the reminder is still `snoozed` (a duplicate email never resets a state you set). This sync is a fast partial sync: only the new message is fetched.

9. **Your decisions survive a re-read.** A normal **Sync now** only fetches mail added since the last sync, so it never re-reads Email C. To make the app re-extract every message (what happens on its own when the stored cursor is more than about a week old), clear the cursor, then sync:

   ```bash
   docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml exec postgres psql -U copilot -d copilot -c "SELECT r.title, r.state, r.due_date, r.user_confirmed_at IS NOT NULL AS confirmed, r.user_edited_at IS NOT NULL AS edited, f.amount, f.due_date AS fact_due FROM reminders r JOIN email_facts f ON f.id = r.fact_id ORDER BY r.title;"
   ```

   ```bash
   docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml exec postgres psql -U copilot -d copilot -c "UPDATE gmail_sync_state SET history_id = NULL;"
   ```

   Click **Sync now** and wait for it to finish (a full sync again, up to two minutes), then run the first query again.

   **Expect:** the two results match. The guaranteed part is the rows you acted on: Garden Rescue (edited and confirmed in step 5) still has the due date you typed and is still `scheduled`, not back in *Needs your check*; Southbank Energy is still `snoozed`; Harbournet is still `done`; Pixelforge Studio is still `dismissed`; and no row count changed. (Rows you never touched are re-extracted; at temperature 0 they normally come back the same, and if one did not, that is a model observation for #131, not a failure of this step.)

## 8. Disconnect & delete

1. Note the counts first, so you can match them to the toast:

   ```bash
   docker compose -f infra/docker/docker-compose.yml -f infra/docker/docker-compose.dev.yml exec postgres psql -U copilot -d copilot -c "SELECT (SELECT count(*) FROM email_facts WHERE source = 'gmail') AS facts, (SELECT count(*) FROM reminders) AS reminders, (SELECT count(*) FROM gmail_sync_state) AS sync_rows;"
   ```

2. In **Settings → Integrations → Gmail** click **Disconnect & delete Gmail data**.

   **Expect:** a dialog titled "Disconnect Gmail and delete its data?" listing four things: revoke access with Google, delete the local token file, delete all bills and reminders found in email, delete the sync history.

3. Click **Disconnect & delete**.

   **Expect:** a success toast "Gmail disconnected. Deleted N bills and M reminders." with the counts from step 1; the card returns to "Not connected" with only **Connect Gmail**; **Upcoming** shows "No upcoming bills. Connect Gmail in Settings to get reminders."

4. **Verify zero rows.** Run the query from step 1 again, straight away.

   **Expect:** `facts = 0`, `reminders = 0`, `sync_rows = 0`.

5. **Verify the token file is gone:**

   ```bash
   ls backend/.local/gmail-token.json
   ```

   **Expect:** "No such file or directory".

6. **Verify Google's side.** Open <https://myaccount.google.com/permissions> in the test account.

   **Expect:** the app is no longer listed. (If the toast instead said Google could not confirm the revoke, the local data is still gone; remove the app's access on that page by hand.)

7. **Verify your documents were untouched.** Open **Sources** and a past chat: both are as they were.

8. **Verify it stays empty after a restart.** With `GMAIL_ENABLED=true` still set, stop the backend (Ctrl+C in the `make dev-be` terminal) and start it again; to skip the test run, start it directly:

   ```bash
   cd backend && uv run uvicorn app.main:app --reload
   ```

   Wait a few seconds (the poll loop runs once at startup), then run the query from step 1 again.

   **Expect:** still `facts = 0`, `reminders = 0`, `sync_rows = 0`, and the Gmail card shows "Not connected" with no failure line. With no token file the sync does nothing until you reconnect.

## 9. Clean up

1. Set `GMAIL_ENABLED=false` in the env file (and remove the demo-only `GMAIL_INITIAL_LOOKBACK_DAYS=2` line), then restart the backend. `curl -i http://localhost:8000/gmail/status` is a `404` again.
2. Delete the seeded emails from the test account, or keep them for the next run.
3. Keep the Google Cloud OAuth client if you plan to use the feature; delete it under *Credentials* otherwise.

## Optional: the weekly reconnect

You can see the reconnect state without waiting 7 days. While connected, remove the app's access at <https://myaccount.google.com/permissions>, then click **Sync now** on the Gmail card. Gmail answers the next call with 401 because the cached access token is no longer accepted; the sync forces one token refresh, Google refuses it with `invalid_grant`, and the app records `reauth_required`.

**Expect (within a few seconds; the card re-checks when the window regains focus or every 30 s):** an amber alert on the Gmail card, "Google expired the Gmail connection…", with a **Reconnect Gmail** button; `GET /gmail/status` shows `"connected": false, "reason": "reauth_required"`; the Upcoming panel still shows your reminders. Clicking **Reconnect Gmail** runs the step 4 flow again and syncing resumes.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Callback tab shows `{"detail":"Invalid Gmail OAuth state"}` | The app was opened on `127.0.0.1`, or through the Compose build, so the state cookie did not reach `localhost:8000` | Open `http://localhost:5175` from `make dev-fe` and connect again |
| Google shows `Error 400: redirect_uri_mismatch` | The redirect URI in Google Cloud differs from `GMAIL_REDIRECT_URI` | Make both exactly `http://localhost:8000/gmail/auth/callback` |
| Google shows `Error 403: access_denied` | The account is not a test user on the consent screen | Add it under Test users (step 1.3) |
| Card says "Missing Gmail OAuth config: …" | Client ID or secret not set, or the backend was not restarted | Set them (step 2.1) and restart |
| "Popup blocker blocked the Gmail connection window." | The browser blocked the new tab | Allow pop-ups for `localhost:5175` |
| Last sync failed: `GmailUnauthorized: Gmail rejected the access token (HTTP 401)` | Gmail rejected the token twice in one sync even after a refresh | Click **Sync now** again; if it repeats, use **Disconnect & delete** and connect again |
| Last sync failed: `… while processing message <id>` | The model call failed, usually because Ollama is not running | Start Ollama and click **Sync now**; the cursor was held, so no mail is skipped |
| Sync finishes, Upcoming is empty | The emails are older than the lookback window, or the panel has not polled yet | Reload the page; check `GMAIL_INITIAL_LOOKBACK_DAYS`; send the emails again |
| Everything lands in Needs your check | Due dates are in the past or more than a year ahead (see [Shifting the dates](#shifting-the-dates)) | Resend with dates a week or two ahead |

## Related

- [Proactive assistant design](proactive-assistant.md) and its [evaluation results](proactive-assistant.md#evaluation-results)
- [ADR-009](adr/adr-009-proactive-assistant.md)
- [Security, section 7](security.md#7-proactive-layer-gmail--m5)
