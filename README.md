# ProsLoop

A self-hostable B2B outreach workspace with prospect review, editable email sequences, multiple Gmail mailboxes, and a remote MCP connector for Claude and ChatGPT. The local demo uses Python 3.11+, SQLite, and a browser. The hosted mode adds account sign-in and isolated workspaces.

### Advanced email HTML

Open **HTML source** in a sequence step to edit email-safe HTML and CSS. Use **Format HTML** for readable source and **Preview email** to switch between desktop and mobile widths. Supported style rules use tag, class or ID selectors, including simple descendant and child selectors. ProsLoop converts those rules into inline CSS for delivery. Media queries, external stylesheets, scripts, remote CSS resources, and unsupported declarations are removed. The visual editor is read-only on styled steps so it preserves their formatting.

## Installation and profile setup

1. Clone this repository and open its project directory:

   ```bash
   git clone https://github.com/yashmakwana61/prosloop.git
   cd prosloop
   python -B app.py
   ```

2. Open http://127.0.0.1:8000. In **Settings → Company profile**, save your company name, website, offer, target market, and booking URL.
3. In **Campaign**, set your geography, prospect count, daily email limit, and follow-up cap. Save the settings, then select **Load samples** to try the Pipeline and sequence editor.
4. When you are ready to add a mailbox, configure Google OAuth below, then use **Settings → Mailboxes → Add Gmail mailbox**. Set the sender name, signature, and mailbox limit. In **Campaign → Sending accounts**, select the mailbox or choose distribution across multiple accounts.
5. Review the email and follow-up steps for an individual lead. Use its **Preview email** panel for a self-test before authorizing a live sequence.

## Hosted installation with Docker

Copy `.env.example` to `.env` outside any public repository and fill in your actual HTTPS origin and OAuth credentials. Generate a persistent session key with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Then build the image and run it behind your reverse proxy:

```bash
docker build -t prosloop:local .
docker volume create prosloop-data
docker run --name prosloop --restart unless-stopped --env-file .env \
  -p 127.0.0.1:8000:8000 -v prosloop-data:/data -d prosloop:local
```

Forward HTTPS to `127.0.0.1:8000` and preserve the public `Host` header. In Google Cloud, register the exact redirect URI `https://YOUR_HOST/oauth/callback`. Open `https://YOUR_HOST/workspace` and sign in to create your workspace. Production backups, Gmail verification, and controlled live tests are covered in the pilot section below.

## Run in draft and test mode

From this folder in PowerShell:

```powershell
Remove-Item Env:SALES_LIVE -ErrorAction SilentlyContinue
python -B app.py
```

Open http://127.0.0.1:8000. Save a company and campaign, load sample prospects, then open one in Live pipeline. Review the initial email and follow-up, queue a simulated sequence, and select **Check now**. Use **Classify sample reply** to try “Please remove me,” “No thanks,” or “I booked a call.” Use **Record outcome** to simulate a bounce or manually confirm a booking. The fictional addresses never leave the app, even in live mode.

Defaults are five emails per UTC day and up to two follow-ups, three days apart. The daily limit includes initial messages and follow-ups. There are separate simulation and Gmail counts. A lower campaign cap applies to existing sequences, and increasing it does not extend a sequence beyond its authorized cap.

## Credentials and real outreach

Set these environment variables in the same PowerShell session before starting the app. Keep the values out of source control.

| Variable | Required for |
|---|---|
| `BRAVE_API_KEY` | Finding companies using the target market and geography |
| `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` | Connecting the operator's Gmail mailbox |
| `SALES_LIVE=1` | Enabling per-prospect authorization of real Gmail sequences |
| `BOOKING_WEBHOOK_SECRET` | Optional signed booking events |
| `SALES_DB` | Optional absolute SQLite path. Defaults to sales.sqlite3 in the current directory |
| `SALES_PORT` | Optional local port. Defaults to 8000 |

In Google Cloud, enable the Gmail API and create a **Web application** OAuth client. Register the exact redirect URI `http://127.0.0.1:8000/oauth/callback` (adjust it if you change the port). Configure the consent screen and add the operator as a test user if your Google project is in testing. Connect Gmail from onboarding. You can also select the downloaded Web OAuth client JSON in Company onboarding instead of setting the two Google environment variables. The local database then stores the client ID and secret alongside the mailbox connection. Treat the database as private. The app requests offline access with the Gmail read-only and send scopes. Google may require verification or additional steps depending on OAuth audience and publishing status. See [Google’s server-side Gmail OAuth instructions](https://developers.google.com/workspace/gmail/api/auth/web-server) and [scope guidance](https://developers.google.com/workspace/gmail/api/auth/scopes).

LeadEngine researches publicly listed work addresses. The requested count is an upper bound. Review each contact and its source before importing. Use the Bouncer verification integration separately before authorizing live sending.

For a real sequence, restart with `SALES_LIVE=1`, connect your account, expand a verified prospect, and explicitly authorize the displayed initial email and follow-up. Only that mailbox can deliver the sequence. Supported Microsoft and SMTP/IMAP mailboxes send threaded follow-ups. For a live delivery check, use a verified business mailbox you control or whose owner explicitly agreed to receive the check.

## Replies and booking

Microsoft and supported SMTP/IMAP connections check the mailbox for replies before sending. Gmail connections use send-only OAuth and queue only the initial email. Earlier Gmail grants require revocation and reconnection. In-flight Gmail follow-ups stop when the scheduler processes them. Existing records stay available for review.

A calendar link click alone does not confirm a booking. The app recognizes explicit prospect replies and supports manual confirmation in the pipeline. For automatic confirmation from a booking provider, use an adapter that validates the provider's event, then posts the confirmed attendee email to `POST /webhooks/booking`. The request body is `{"event":"booking.confirmed","email":"attendee@company.com"}`. Send `X-Booking-Timestamp` as Unix seconds and `X-Booking-Signature` as lower-case hex HMAC-SHA256 over the timestamp, a period, and the exact body bytes. The receiver matches the attendee to an existing real prospect and accepts timestamps within five minutes. No provider-specific adapter is bundled.

## Deployment

Run one Python process continuously on a private machine or VM with outbound HTTPS access and a persistent writable disk. Open the UI on the same machine, or forward its loopback port privately with the same local port and OAuth redirect. The app binds to loopback and is designed for a single trusted operator. Keep the SQLite file and backups private because they contain mailbox tokens and prospect data. Restart with the same database to resume scheduled work. Keep any booking relay private or expose only its authenticated webhook path through an HTTPS adapter. The app is delivered locally and has no public hosting requirement.

Publicly listed prospects can be reviewed as drafts. With Bouncer configured, open one and select **Verify mailbox**. Live authorization requires separate mailbox verification, a connected sender, and live mode. LeadEngine supports public search without a Brave key.

## Hosted ProsLoop

The Dockerfile runs the multi-account entry point. Put it behind an HTTPS reverse proxy that forwards the original Host header. Set SALES_ORIGIN to https://loop.precisefect.com, GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET for the production Web OAuth client, and LOOP_SESSION_KEY to a persistent random secret of at least 32 characters. Mount private persistent storage at /data. Register https://loop.precisefect.com/oauth/callback in Google Cloud. Keep live mode off until the production OAuth flow and test-mailbox workflow are verified. Optionally configure Brave for public search and Bouncer for mailbox verification. Each authorized Google account gets a separate database. The hosted entry point supports reply-based and manual booking confirmation and an optional signed Calendly webhook.

### Hosted account sign-in

Google sign-in uses identity-only permissions by default. The combined sign-in and Gmail option asks for Gmail permissions too. Any signed-in user can connect Gmail separately from Company onboarding. Connecting a mailbox stays inside the current workspace. The app does not merge accounts based on matching email addresses.

For Google, set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET and register https://loop.precisefect.com/oauth/callback.

For Apple, register a Services ID and the HTTPS return URL https://loop.precisefect.com/oauth/apple/callback. Set LOOP_APPLE_CLIENT_ID, LOOP_APPLE_TEAM_ID, and LOOP_APPLE_KEY_ID. Mount the Apple private key outside the source directory and set LOOP_APPLE_KEY_FILE to its readable path. The hosted Docker image installs the JWT verification library.

For email and password signup, configure LOOP_SMTP_HOST, LOOP_SMTP_PORT (465 by default, or a STARTTLS port such as 587), LOOP_SMTP_USER, LOOP_SMTP_PASSWORD, and LOOP_SMTP_FROM. The verified sender delivers a one-time link with a 30-minute lifetime. Opening the link shows a confirmation form to prevent automated email scanners from consuming it. Verification emails are transactional and independent of sales outreach.

Back up the private account database and workspace volume. Serve the hosted app over HTTPS so browsers can accept its secure session cookies.

### In-house mailbox verification pilot

Install the hosted requirements and set `LOOP_VERIFIER_FROM` to an address on a domain the deployment operator controls. The VPS must be able to resolve public DNS and connect to public IPv4 mail servers on TCP port 25. **Verify mailbox** can first use the in-house checker on real draft leads.

The check performs DNS and SMTP recipient checks and never submits a message. Results are saved on the lead as an advisory status. The pilot limits concurrent requests, throttles checks per domain, and caches results in memory. Test with mailboxes and recipient domains you control. A pilot result does not authorize live sending.

Optionally set `BOUNCER_API_KEY` as a server secret. ProsLoop sends the lead's email address to Bouncer only if the in-house check is inconclusive, or uses Bouncer directly if the in-house checker is unavailable. Only a Bouncer deliverable result marks the lead verified. Workspace Gmail connection and live sending must still be enabled separately.

### Claude and ChatGPT connectors

Both clients use `https://YOUR_HOST/mcp` (Streamable HTTP). Use the HTTPS origin of your hosted installation. Claude and ChatGPT must be able to reach that URL from their cloud services. Complete your ProsLoop profile and campaign settings first. **Settings → Chat connectors → Disconnect chat connectors** revokes the workspace’s grants.

- **Claude:** Open **Customize → Connectors → Add custom connector**. Name it **ProsLoop** and paste your MCP URL. Select OAuth with automatic registration. If the client asks for a pre-registered OAuth client, use `loop-claude` with a blank secret. The allowed redirect URI is `https://claude.ai/api/mcp/auth_callback`. Complete ProsLoop sign-in and consent, then enable the connector in the chat. [Claude setup guide](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
- To let an assistant change company profile, campaign settings, or a mailbox signature, request the corresponding OAuth scope: update_company_profile, update_campaign_settings, update_email_signature (plain text), or update_email_signature_html (formatted text and image). Include loop:drafts for reading the current setup and revision. Reconnect existing accounts to grant additional scopes. The assistant must confirm explicit edits and use the latest revision. These tools do not authorize outreach.
- **ChatGPT:** On the web, open **Plugins → + → Add custom MCP server**, name it **ProsLoop**, enter your MCP URL, and choose OAuth. Use automatic registration when available. If your setup asks for a pre-registered public client, use `loop-chatgpt`, no secret, and scope `loop:drafts`. The default callback is `https://chatgpt.com/connector_platform_oauth_redirect`. Set `LOOP_CHATGPT_CALLBACK` if your client supplies a different HTTPS callback on `chatgpt.com`. Finish ProsLoop sign-in and consent. Workspace permissions may control access. [OpenAI setup guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)
- To verify either connection, ask “Read my campaign criteria in ProsLoop.” To try a write, ask it to draft a sequence for a lead, show the draft to you, then save it after your approval. Sending still requires authorization in the ProsLoop workspace.

### LeadEngine and OpenAI plans

- Both find_prospects and preview_public_leads use LeadEngine. Review candidate sources before importing through import_public_lead_drafts.
- Set OPENAI_API_KEY and optionally LOOP_OPENAI_MODEL for in-app generation. Independently written drafts do not use this allowance.

### Workspace setup and subscriptions

New hosted accounts start at /workspace#onboard. Existing users can resume from Settings > Guided setup. Website suggestions require a click to read the public site and another to apply each value. Mailbox setup can be skipped. Finishing saves preferences without authorizing outreach. Campaigns share contacts, suppression, daily safety limits and workspace credits.

| Plan | USD monthly / yearly | LeadEngine | Paid checks / AI drafts / send attempts per month | Mailboxes / campaigns |
|---|---|---|---|---|
| Free | 0 | 75 added monthly, up to 900 per year | 25 / 5 / 500 | 1 / 1 |
| Founder | 19 / 190 | 1,000 monthly | 500 / 200 / 5,000 | 3 / 5 |
| Growth | 49 / 490 | 3,500 monthly | 2,000 / 1,000 / Unlimited | 10 / 20 |

Growth has no monthly email quota. Daily mailbox and campaign limits, explicit authorization and suppression still apply. The API returns null for unlimited email limits and remaining counts while tracking actual attempts.

Each workspace starts its UTC credit year on first metered access after installation. Free credits accumulate until the anniversary. Purchased credits are used last and carry forward. A new normalized work address costs one credit at preview. Repeat addresses, empty results, personal research submitted for source checking, sheet imports and importing previews cost no discovery credits. Searches stop at zero balance. A workspace can start up to 60 searches per hour. The existing LOOP_PAID_WORKSPACES pilot list maps to Founder until replaced by a subscription.

Open /workspace#billing for usage, receipts and checkout. Refresh both MCP clients after deployment for get_subscription, get_credit_balance, get_usage_summary, estimate_lead_cost and get_upgrade_link. No MCP tool purchases a plan or approves email.

### Release checklist

1. Stop the worker and back up the entire data volume and encryption secrets before upgrading. Keep the workspace database filenames stable. SQLite creates meter and charges tables automatically. Old provider counters are not carried into the new allowance. Restore database and application together if rolling back. Use one application process per data directory.
2. Set a persistent random LOOP_MAIL_KEY of at least 32 characters before the first upgraded save. The server otherwise uses LOOP_SESSION_KEY. Changing the effective key without re-encryption breaks stored credentials. Gmail tokens are encrypted on the next save. Use a separate data volume and separate keys for staging with SALES_LIVE=0. Check for old landing.html bind mounts that override the image.
3. For Microsoft, register the HTTPS origin plus /oauth/microsoft as a web redirect. Configure MICROSOFT_CLIENT_ID and MICROSOFT_CLIENT_SECRET and grant delegated offline_access, IMAP.AccessAsUser.All and SMTP.Send. Authenticated SMTP and IMAP must be enabled. Other mailboxes require a public IPv4 hostname, TLS on 465/993 or STARTTLS on 587/143, and a full email address as username. Connection tests only authenticate and select the inbox read-only. Review uncertain SMTP deliveries manually.
4. Use a dedicated Razorpay test account and data directory first. Create four USD plans with interval 1 and monthly or yearly periods at the prices above. Set the key pair, webhook secret, mode and plan IDs in .env.example on the server. Route HTTPS POST /webhooks/razorpay without rewriting the request body. Subscribe to subscription.charged, subscription.pending, subscription.halted, subscription.cancelled, subscription.expired, subscription.completed, subscription.paused, subscription.resumed, payment_link.paid and refund.processed. Disable any legacy static test checkout.
5. Check USD eligibility, successful and failed test checkouts, duplicate events, renewal, three days of pending-payment grace, cancellation and refunds. Only signed captured payments grant access. Packs of 250 / 1,000 / 3,000 cost $7 / $19 / $49. Verify each mailbox provider with dedicated staging accounts. Switch to a separate live deployment with live plan IDs and webhook secret only after these checks pass. Never reuse the test volume for production.

The hosted home page is the public ProsLoop landing page. Use /workspace to reach sign-in and the authenticated workspace. For the local build, /welcome opens the landing preview.

## Production pilot

- Start with live outreach disabled. In a draft lead, open **Preview email** and choose **Send test to my mailbox**. Confirm the displayed address. Tests go to the selected connected Gmail address, use the current step and signature, add a [Test] subject prefix, and stay out of the sequence. Each mailbox has five test attempts per UTC day.
- For uncertain delivery, check the original Message-ID in your mail provider. ProsLoop keeps the step on hold to prevent duplicate sends.
- Use **Pipeline** for the last scheduler check and oldest overdue message, and **Settings → Mailboxes** for the last successful inbox sync. Point an uptime monitor at **/healthz**. It returns HTTP 503 when the hosted scheduler has gone three minutes without a completed check. Hosted worker logs report failures and sustained overdue outreach without contact details.
- For automatic booking confirmation, use **Settings → Calendly → Set up Calendly**. Create a Calendly webhook subscription for **invitee.created** using the displayed webhook URL and signing key. Keep the key private. The hosted app validates the signature and timestamp, deduplicates deliveries, and stops future outreach for matching booked leads. Calendar cancellations do not restart sequences. The previous local signed booking relay remains separate.
- Keep one hosted scheduler process per data volume. Configure production Gmail OAuth and verify test-mailbox delivery before enabling live outreach. Use owned test mailboxes to verify Gmail sender assignment and reconnect behavior, and reply suppression on Microsoft or SMTP/IMAP. Confirm a Calendly booking on the configured account before relying on automatic booking in the pilot.

### SQLite backup and restore drill

Use a private backup location and run the snapshot during a quiet period. Each database is individually snapshotted using SQLite's backup API. To take a point-in-time backup across the whole workspace, stop writes for the backup window. The snapshots contain private mailbox and prospect data.

```bash
python backup.py backup /data /private-backups/prosloop-pilot
python backup.py restore /private-backups/prosloop-pilot /private-backups/restore-check
```

Both destinations must be new directories. Backup and restore verify SQLite integrity, and restore verifies every checksum before copying. For a real recovery, stop the app, restore into a new private data directory, and point the app at that directory after verification.

## License

ProsLoop’s source is available under the [MIT License](LICENSE). The bundled Quill editor is distributed under its [BSD license](vendor/quill.LICENSE). Google’s sign-in mark is a separate brand asset and is subject to [Google’s branding guidelines](https://developers.google.com/identity/branding-guidelines).

### Guided campaign setup

Open **Campaign → Set up campaign**. ProsLoop stores one campaign per workspace.
Saving setup updates that campaign and the shared company profile. Saved edits and
selected draft prospects are available under **Resume setup** after signing in again.
You can save before connecting Gmail. Research and AI drafting run only when requested.

The final review validates the selected mailbox, verified addresses and saved
messages. Authorizing queues the reviewed sequences for the scheduler. A changed
review must be reopened before it can be authorized. Saved setup alone never
queues outreach. Existing databases need no migration.

Authenticated Claude and ChatGPT clients can use get_campaign_setup and
save_campaign_setup to read blockers and save explicit changes. Use the revision
from the latest read when saving. Authorization takes place in the workspace UI.


### LeadEngine in a private ChatGPT plugin

LeadEngine MCP tools are enabled by default. Set LOOP_LEADENGINE_ENABLED=0 to hide them. Refresh the
tools in the private ChatGPT plugin connected to that instance. Discovery uses
Brave when `BRAVE_API_KEY` is set, or the key-free Google, Yandex, Bing and DuckDuckGo backends otherwise. It searches with
saved campaign criteria and reads company websites for published work addresses.
The preview contains sources for the person and address and expires after 30 minutes.

Try asking: “Read my campaign criteria. Find up to five matching leads with
LeadEngine and show me their sources. Wait for me to select which leads to import.”
After selecting leads, ask ChatGPT to import the selected candidates, use their
source evidence to write personalized sequences, and save the sequences as drafts.
Review them in **Pipeline** and use **Verify mailbox** in ProsLoop. Live sending
still requires mailbox verification and explicit authorization.

### Paced sending

Set an opening and closing hour in Campaign, using the workspace time zone.
A mailbox waits five minutes between live outreach attempts across campaigns.
Managed pacing uses a ProsLoop ceiling of 25 attempts per mailbox per UTC day.
Custom mode uses the saved mailbox cap. Existing approvals still retain their
approved caps. Provider limits are published estimates and account restrictions
may be lower. Follow-ups use the same schedule and original mailbox.

After every 100 newly recorded accepted sends, the mailbox health snapshot
summarizes recorded bounces, uncertain deliveries, and inbox-sync status.
This readout uses the workspace's existing signals. Inbox placement and spam
complaint telemetry require separate provider integrations.

### Sending diagnostics

`get_sending_diagnostics` and `get_mailbox_rotation_status` are read-only tools
under `read_workspace`. Daily campaign and mailbox limits count attempts.
The campaign accepted count tracks provider acceptance. The subscription email
counter tracks charged attempts for its active billing period, including self-tests
and uncertain sends. Provider acceptance does not guarantee inbox placement.
Earlier usage entries may have no message reference, so the reconciliation
reports them separately without rewriting usage history.

### Workspace automation permissions

Request only the permissions needed by the connector. For the full workspace
workflow, request these space-separated OAuth scopes and reconnect to consent:

```text
loop:drafts update_company_profile update_campaign_settings update_email_signature update_email_signature_html read_workspace manage_campaigns manage_pipeline manage_sequences manage_mailboxes verify_mailboxes prepare_live_sending
```

The connector can access pipeline and activity data, manage campaign drafts,
save formatted sequences, use available AI drafting credits, verify prospect
mailboxes, and manage settings for connected senders. Sign-in, new mailbox
provider consent, and checkout open in the browser. The connector never
receives mailbox passwords or OAuth tokens.

Select drafts with `select_campaign_drafts`. Run `get_campaign_send_approval`
to check blockers and get a link to the reviewed campaign. If signed out, sign
in to ProsLoop and reopen the link. Review the messages and click **Authorize
sending** in ProsLoop. That queues approved messages for the existing scheduler.
A changed campaign or draft requires a fresh review. Existing OAuth tokens keep
their original scopes until the user reconnects and consents.

## Pipeline imports and ChatGPT

Install requirements-hosted.txt for local runs too. On Pipeline, choose **Import sheet**. Upload a UTF-8 CSV or first worksheet of an XLSX, map name, company and work email, optionally job title and research note, then test. Correct all errors before importing. Limits are 2 MiB, 80 columns and 1,000 contacts. Use values only. Testing writes no records. Changing the sheet, mapping, profile or matching addresses can require another test. All inserted contacts start as unverified drafts.

**Find prospects** uses LeadEngine with the saved campaign and previews up to ten new matches. Configured search provider credits may apply. Select matches to recheck their sources and add drafts. The most recent search replaces the workspace preview. Both paths skip addresses already present in any stage, ignoring case and surrounding spaces. This does not merge separate addresses for the same person or remove historical duplicates.

Select up to 20 visible real drafts or filter the pipeline down to that many. **ChatGPT sequences** shows the prompt for those IDs. Use **Copy & open ChatGPT**, paste into a chat with the correct ProsLoop connector enabled and submit. Review connector permissions. Saving replaces existing sequence content. Refresh drafts to review. Verification and sending approval stay in ProsLoop.

## Automatic container deployment

Pull requests to main build and test the Linux amd64 container without deployment credentials. Pushes to main and manual runs on main deploy the tested image over SSH. No registry credentials are required.

1. Use an existing single-replica Docker Compose v2 service on the VPS with Bash, flock and Docker access. Set its image to **prosloop:current**, pull_policy to **never**, with an existing writable persistent mount at **/data**, HTTPS SALES_ORIGIN, LOOP_SESSION_KEY and your existing environment, network and reverse proxy settings. Keep one scheduler. If using docker run, first back up /data, tag the running image as prosloop:current and migrate the existing settings and volume to Compose in a maintenance window. Stop the old instance before starting Compose. Check /healthz and your workspace before enabling deployment. The workflow refuses an unrecognized running image tag or missing /data mount.
2. Restrict the GitHub **production** environment to main. Add secrets VPS_HOST (hostname only), VPS_USER, VPS_SSH_KEY (dedicated private key) and VPS_KNOWN_HOSTS (verified OpenSSH host-key line, with [host]:port for custom ports). Install its public key on the VPS. Docker privileges are highly sensitive. Protect main and review changes to workflow and deployment files.
3. Set environment variable VPS_APP_DIR to the absolute writable Compose project directory, VPS_SERVICE to the service name (default prosloop) and VPS_PORT to the SSH port (default 22). Use the same Compose project name and files as the running service. Keep application secrets on the server.
4. Run **ProsLoop container** on main. Verify Actions logs and public /healthz. The script recreates only the selected service and checks its internal /healthz. Startup failure triggers an attempt to restore the previous image, also tagged prosloop:previous. This does not restore data. Keep independent backups and monitor disk usage for old release tags.


## Workspace data and admin oversight

Hosted workspace owners can download JSON or request full workspace deletion in **Settings → Data controls**. The export includes prospect and campaign data, lists, and mailbox settings. It excludes credential stores, authentication grants, and internal billing records. Pipeline lead deletion removes the contacts and scheduled work, and retains recipient fingerprints for previously contacted, suppressed, or uncertain addresses. List deletion removes only the list. Workspace deletion removes the saved workspace and its password login and MCP grants. A workspace tombstone prevents existing sessions and the same sign-in identity from recreating the workspace. Resolve an active subscription or checkout first. Backups and prior recipient deliveries have their own retention.

Set `LOOP_ADMIN_WORKSPACES` to a comma-separated set of explicitly approved workspace IDs to expose **Admin**. The read-only dashboard aggregates represented users, retained workspaces, campaign activity, and usage. It does not list individual users, contacts, messages, or secrets. Historical OAuth identities with no retained workspace cannot be counted.

Authorized administrators can search the Users and workspaces table by account email, provider, or company. The table shows email signup time when recorded and the first recorded social sign-in separately. Historical social accounts appear with workspace details until they sign in again. Usage uses each account's current billing periods. Campaign totals reflect retained records. Credentials, message bodies, recipient addresses, and payment identifiers are excluded from the admin roster.

### Google OAuth send-only migration

Deploy the send-only release before changing the submitted scopes. Remove restricted scopes in Google Cloud, revoke older grants in Google Account permissions, and reconnect Gmail with email identity and gmail.send. Inventory historical Gmail data and confirm the required handling with Google's verification team. ProsLoop preserves existing workspace records. Update the verification demo to show send-only authorization and manual handling of replies.
