# ProsLoop

A self-hostable B2B outreach workspace with prospect review, editable email sequences, multiple Gmail mailboxes, and a remote MCP connector for Claude and ChatGPT. The local demo uses Python 3.11+, SQLite, and a browser. The hosted mode adds account sign-in and isolated workspaces.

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
| `HUNTER_API_KEY` | Finding publicly sourced business contacts and verifying deliverability |
| `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` | Connecting the operator's Gmail mailbox |
| `SALES_LIVE=1` | Enabling per-prospect authorization of real Gmail sequences |
| `BOOKING_WEBHOOK_SECRET` | Optional signed booking events |
| `SALES_DB` | Optional absolute SQLite path. Defaults to sales.sqlite3 in the current directory |
| `SALES_PORT` | Optional local port. Defaults to 8000 |

In Google Cloud, enable the Gmail API and create a **Web application** OAuth client. Register the exact redirect URI `http://127.0.0.1:8000/oauth/callback` (adjust it if you change the port). Configure the consent screen and add the operator as a test user if your Google project is in testing. Connect Gmail from onboarding. You can also select the downloaded Web OAuth client JSON in Company onboarding instead of setting the two Google environment variables. The local database then stores the client ID and secret alongside the mailbox connection. Treat the database as private. The app requests offline access with the Gmail read-only and send scopes. Google may require verification or additional steps depending on OAuth audience and publishing status. See [Google’s server-side Gmail OAuth instructions](https://developers.google.com/workspace/gmail/api/auth/web-server) and [scope guidance](https://developers.google.com/workspace/gmail/api/auth/scopes).

Real research can run in draft mode and may consume provider credits. The requested count is an upper bound. The legacy Hunter connector takes up to one named senior contact per search-result domain and requires a public contact source and a Hunter verifier result of valid. Search results and contacts still need your review for fit. See [Brave Search](https://api-dashboard.search.brave.com/documentation/services/web-search) and [Hunter API](https://hunter.io/api-documentation/v2).

For a real sequence, restart with `SALES_LIVE=1`, connect your account, expand a verified prospect, and explicitly authorize the displayed initial email and follow-up. Only that mailbox can deliver the sequence. Gmail sends threaded follow-ups. For a live delivery check, use a verified business mailbox you control or whose owner explicitly agreed to receive the check.

## Replies and booking

The scheduler checks Gmail before a due send, about every 30 seconds while the app is running. It recognizes common opt-out, rejection, delivery failure, and explicit booking signals. Other replies pause the sequence for review. If Gmail sync fails for a mailbox, that scheduler pass skips sends from that mailbox. Opt-out, rejection, bounce, booking, and the cap cancel pending messages when recorded. The same email is kept in the pipeline after it stops, preventing repeat enrollment. A Gmail delivery with an uncertain result is held for review to avoid sending duplicates.

A calendar link click alone does not confirm a booking. The app recognizes explicit prospect replies and supports manual confirmation in the pipeline. For automatic confirmation from a booking provider, use an adapter that validates the provider's event, then posts the confirmed attendee email to `POST /webhooks/booking`. The request body is `{"event":"booking.confirmed","email":"attendee@company.com"}`. Send `X-Booking-Timestamp` as Unix seconds and `X-Booking-Signature` as lower-case hex HMAC-SHA256 over the timestamp, a period, and the exact body bytes. The receiver matches the attendee to an existing real prospect and accepts timestamps within five minutes. No provider-specific adapter is bundled.

## Deployment

Run one Python process continuously on a private machine or VM with outbound HTTPS access and a persistent writable disk. Open the UI on the same machine, or forward its loopback port privately with the same local port and OAuth redirect. The app binds to loopback and is designed for a single trusted operator. Keep the SQLite file and backups private because they contain mailbox tokens and prospect data. Restart with the same database to resume scheduled work. Keep any booking relay private or expose only its authenticated webhook path through an HTTPS adapter. The app is delivered locally and has no public hosting requirement.

Publicly listed prospects can be reviewed as drafts. With HUNTER_API_KEY configured, open one and select **Verify mailbox**. Live authorization for that prospect unlocks after Hunter reports a valid mailbox, Gmail is connected, and live mode is enabled. LeadEngine supports public search without a Brave key.

## Hosted ProsLoop

The Dockerfile runs the multi-account entry point. Put it behind an HTTPS reverse proxy that forwards the original Host header. Set SALES_ORIGIN to https://loop.precisefect.com, GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET for the production Web OAuth client, and LOOP_SESSION_KEY to a persistent random secret of at least 32 characters. Mount private persistent storage at /data. Register https://loop.precisefect.com/oauth/callback in Google Cloud. Keep live mode off until the production OAuth flow and test-mailbox workflow are verified. Configure Brave and Hunter server-side for research and mailbox verification. Each authorized Google account gets a separate database. The hosted entry point supports reply-based and manual booking confirmation and an optional signed Calendly webhook.

### Hosted account sign-in

Google sign-in uses identity-only permissions by default. The combined sign-in and Gmail option asks for Gmail permissions too. Any signed-in user can connect Gmail separately from Company onboarding. Connecting a mailbox stays inside the current workspace. The app does not merge accounts based on matching email addresses.

For Google, set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET and register https://loop.precisefect.com/oauth/callback.

For Apple, register a Services ID and the HTTPS return URL https://loop.precisefect.com/oauth/apple/callback. Set LOOP_APPLE_CLIENT_ID, LOOP_APPLE_TEAM_ID, and LOOP_APPLE_KEY_ID. Mount the Apple private key outside the source directory and set LOOP_APPLE_KEY_FILE to its readable path. The hosted Docker image installs the JWT verification library.

For email and password signup, configure LOOP_SMTP_HOST, LOOP_SMTP_PORT (465 by default, or a STARTTLS port such as 587), LOOP_SMTP_USER, LOOP_SMTP_PASSWORD, and LOOP_SMTP_FROM. The verified sender delivers a one-time link with a 30-minute lifetime. Opening the link shows a confirmation form to prevent automated email scanners from consuming it. Verification emails are transactional and independent of sales outreach.

Back up the private account database and workspace volume. Serve the hosted app over HTTPS so browsers can accept its secure session cookies.

### In-house mailbox verification pilot

Install the hosted requirements and set `LOOP_VERIFIER_FROM` to an address on a domain the deployment operator controls. The VPS must be able to resolve public DNS and connect to public IPv4 mail servers on TCP port 25. With no Hunter key configured, **Verify mailbox** uses the in-house checker on real draft leads.

The check performs DNS and SMTP recipient checks and never submits a message. Results are saved on the lead as an advisory status. The pilot limits concurrent requests, throttles checks per domain, and caches results in memory. Test with mailboxes and recipient domains you control. A pilot result does not authorize live sending.

Optionally set `BOUNCER_API_KEY` as a server secret. When Hunter is not configured, ProsLoop sends the lead's email address to Bouncer only if the in-house check is inconclusive, or uses Bouncer directly if the in-house checker is unavailable. Only a Bouncer deliverable result marks the lead verified. Workspace Gmail connection and live sending must still be enabled separately.

### Claude and ChatGPT connectors

Both clients use `https://YOUR_HOST/mcp` (Streamable HTTP). Use the HTTPS origin of your hosted installation. Claude and ChatGPT must be able to reach that URL from their cloud services. Complete your ProsLoop profile and campaign settings first. **Settings → Chat connectors → Disconnect chat connectors** revokes the workspace’s grants.

- **Claude:** Open **Customize → Connectors → Add custom connector**. Name it **ProsLoop** and paste your MCP URL. Select OAuth with automatic registration. If the client asks for a pre-registered OAuth client, use `loop-claude` with a blank secret. The allowed redirect URI is `https://claude.ai/api/mcp/auth_callback`. Complete ProsLoop sign-in and consent, then enable the connector in the chat. [Claude setup guide](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
- **ChatGPT:** On the web, open **Plugins → + → Add custom MCP server**, name it **ProsLoop**, enter your MCP URL, and choose OAuth. Use automatic registration when available. If your setup asks for a pre-registered public client, use `loop-chatgpt`, no secret, and scope `loop:drafts`. The default callback is `https://chatgpt.com/connector_platform_oauth_redirect`. Set `LOOP_CHATGPT_CALLBACK` if your client supplies a different HTTPS callback on `chatgpt.com`. Finish ProsLoop sign-in and consent. Workspace permissions may control access. [OpenAI setup guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)
- To verify either connection, ask “Read my campaign criteria in ProsLoop.” To try a write, ask it to draft a sequence for a lead, show the draft to you, then save it after your approval. Sending still requires authorization in the ProsLoop workspace.

### Hunter and OpenAI plans

- Set `HUNTER_API_KEY` on the server. For the legacy find_prospects connector tool, without a Brave key, Loop uses Hunter Discover for companies, then Hunter Domain Search and Email Verifier. A Brave key keeps Brave as the company discovery source.
- Free workspaces receive 10 company research attempts per UTC calendar month. Pro receives 500 company attempts and 500 in-app OpenAI draft requests. One company attempt covers a domain lookup and at most one mailbox verification. Attempts can yield no prospect, and failed paid calls still occupy an allowance slot. Browser and connector usage share the same budget.
- Set `OPENAI_API_KEY` and optionally `LOOP_OPENAI_MODEL` (default `gpt-6.1-terra`). Loop requests one structured draft with distinct follow-ups. Only a Pro workspace can invoke it. Free users can edit drafts or save copy produced by Claude or ChatGPT.
- During the pilot, set `LOOP_PAID_WORKSPACES` to a comma-separated list of workspace database stems. Grant Pro only after confirming the account. This is a server-side entitlement, with no checkout or payment synchronization built in.

The hosted home page is the public ProsLoop landing page. Use /workspace to reach sign-in and the authenticated workspace. For the local build, /welcome opens the landing preview.

## Production pilot

- Start with live outreach disabled. In a draft lead, open **Preview email** and choose **Send test to my mailbox**. Confirm the displayed address. Tests go to the selected connected Gmail address, use the current step and signature, add a [Test] subject prefix, and stay out of the sequence. Each mailbox has five test attempts per UTC day.
- When a send is uncertain, open the lead's **Activity** and choose **Check Gmail for original**. The scheduler persists the RFC Message-ID before asking Gmail to send. Finding a matching message records delivery without sending again. Retrying requires a second lookup, at least two minutes after the first miss and at least five minutes after the original attempt. Older held sends without a stored ID require manual review.
- Use **Pipeline** for the last scheduler check and oldest overdue message, and **Settings → Mailboxes** for the last successful inbox sync. Point an uptime monitor at **/healthz**. It returns HTTP 503 when the hosted scheduler has gone three minutes without a completed check. Hosted worker logs report failures and sustained overdue outreach without contact details.
- For automatic booking confirmation, use **Settings → Calendly → Set up Calendly**. Create a Calendly webhook subscription for **invitee.created** using the displayed webhook URL and signing key. Keep the key private. The hosted app validates the signature and timestamp, deduplicates deliveries, and stops future outreach for matching booked leads. Calendar cancellations do not restart sequences. The previous local signed booking relay remains separate.
- Keep one hosted scheduler process per data volume. Configure production Gmail OAuth and verify test-mailbox delivery before enabling live outreach. Use two owned Gmail mailboxes to verify sender assignment, reply suppression, and disconnect/reconnect. Confirm a Calendly booking on the configured account before relying on automatic booking in the pilot.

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

Set `LOOP_LEADENGINE_ENABLED=1` on an isolated ProsLoop instance, then refresh the
tools in the private ChatGPT plugin connected to that instance. Discovery uses
Brave when `BRAVE_API_KEY` is set, or DuckDuckGo and Bing otherwise. It searches with
saved campaign criteria and reads company websites for published work addresses.
The preview contains sources for the person and address and expires after 30 minutes.

Try asking: “Read my campaign criteria. Find up to five matching leads with
LeadEngine and show me their sources. Wait for me to select which leads to import.”
After selecting leads, ask ChatGPT to import the selected candidates, use their
source evidence to write personalized sequences, and save the sequences as drafts.
Review them in **Pipeline** and use **Verify mailbox** in ProsLoop. Live sending
still requires mailbox verification and explicit authorization.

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

