# Collaborative Calendar Runbook

Operating notes for the three projects on this Mac: the calendar service, the chatbot, and the test bench.
Everything runs in Docker Compose. Commands assume you are in the folder named in each section.

Status key: **live** = works now; **planned** = not wired up yet (see [Known gaps](#known-gaps)).

## GroupMe Accounts
We have the one main account that participates in the production group me account as a member, as well as the test group me.  

The chatbot is configured to be called for every message using the webhook.  The chatbot can reply to the group.  The chatbot cannot DM the admin.

To allow DMs, the chatbot has to have an account that it can use that it impersonates.  It can then DM the admin account

| Account | Purpose |
|---------|---------|
|<account email, not recorded here> | GroupMe Rep for 43|
|<account email, not recorded here> | Assumed by chatbot to message admin|

## 1. URLs

Domain: `collaborative-calendar.site` (bought from Cloudflare).

### Public (through Cloudflare)

| URL | Points to | Status |
|-----|-----------|--------|
| `https://calendar.collaborative-calendar.site` | Calendar service, prod (`http://localhost:8007`) | planned |
| `https://chatbot.collaborative-calendar.site/webhook?token=<WEBHOOK_TOKEN>` | Chatbot ingest, prod (`http://localhost:8000`): the prod GroupMe callback URL | planned |
| `https://devo-calendar.collaborative-calendar.site` | Calendar service, devo / test instance (`http://localhost:7007`) | planned |
| `https://devo-chatbot.collaborative-calendar.site/webhook?token=<WEBHOOK_TOKEN>` | Chatbot ingest, devo: the devo GroupMe callback URL | planned |
| `https://collaborative-calendar.site` | Not used | — |

The replay tool and test bench are not public. Use `localhost` for them (table below).

The calendar's public and local routes need the `X-API-Key` header, except `/health`. Each instance has its own key in its `.env`.

Prod and devo each run their own tunnels on their own machine, with their own tokens. The hostnames are a proposal. The root domain has no service behind it.

### Local (this Mac only, not public)

| URL | Points to | Project |
|-----|-----------|---------|
| `http://localhost:7007/health` | Calendar service, test instance (test spreadsheet and Supabase) | 95calendar |
| `http://localhost:8007/health` | Calendar service, production instance | 95calendar |
| `http://localhost:8000/healthz` | Chatbot ingest (webhook receiver) | CollaborativeAIChatbot |
| `http://localhost:8001` | Chatbot replay tool (traces, prompts, LLM settings) | CollaborativeAIChatbot |
| `http://localhost:8002` | Chatbot agent (internal; no host port by default) | CollaborativeAIChatbot |
| `http://localhost:9325` | ElasticMQ queue web UI (queue depths, dead letters) | CollaborativeAIChatbot |
| `localhost:5432` | Postgres (chatbot_test database) | CollaborativeAIChatbot |
| `http://localhost:9324` | ElasticMQ queue API | CollaborativeAIChatbot |
| `http://localhost:8010` | Test bench driver web UI | CollaborativeChatbotTestBench |

## 2. Repositories

| Project | GitHub | Local folder | Branch in use |
|---------|--------|--------------|---------------|
| Calendar service (95calendar) | [intellectcubed/95calendar](https://github.com/intellectcubed/95calendar) | `~/Projects/python/95calendar` | `main` (uncommitted changes in DOCKER.md, docker-compose.yml, docs/api.md, run_local.sh, RUNNING_LOCALLY.md) |
| Chatbot (CollaborativeAIChatbot) | [intellectcubed/CollaborativeAIChatbot](https://github.com/intellectcubed/CollaborativeAIChatbot) | `~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot` | `feature/replay-prompts-tab` |
| Test bench (CollaborativeChatbotTestBench) | [intellectcubed/CollaborativeChatbotTestBench](https://github.com/intellectcubed/CollaborativeChatbotTestBench) | `~/Projects/GratitudeDrivenAICohort2026/CollaborativeChatbotTestBench` | `main` |

Do not use the copy at `~/Projects/python/ems/95calendar`. It is an older copy for AWS Lambda deployment.

## 3. Deploy to Docker

Each project keeps its settings in a `.env` file (git-ignored). Copy the matching `.env.example` first and fill it in. Dev and prod chatbot values differ, so each machine has its own `.env`.

### Calendar service

```bash
cd ~/Projects/python/95calendar
```

Needs `.env` and `config/credentials.json` (the Google service account).

Each instance needs its own API key in its `.env`. Generate one per environment, and never reuse a key between devo and prod:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Add it to `~/Projects/python/95calendar/.env` as `CALENDAR_API_KEY=<key>` on that machine. Every request except `/health` must send it in the `X-API-Key` header.

Start devo (test instance) only:

```bash
docker compose up -d --build calendar-test
```

Start prod only:

```bash
docker compose up -d --build calendar-prod
```

Name only the services you want. Naming nothing starts both instances.

Check the instance you started:

```bash
curl http://localhost:7007/health
```

```bash
curl http://localhost:8007/health
```

Check the key works. This call should be refused:

```bash
curl -i "http://localhost:7007/?action=get_schedule_day&date=20251110"
```

The same call with the key should succeed (replace `<key>` with the instance's `CALENDAR_API_KEY`):

```bash
curl -H "X-API-Key: <key>" "http://localhost:7007/?action=get_schedule_day&date=20251110"
```

### Chatbot

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
```

Needs `.env` at the repo root (see `.env.example`). For admin direct messages, set `GROUPME_ADMIN_USER_ID` and `GROUPME_ACCESS_TOKEN`. For live GroupMe replies, set `GROUPME_BOT_ID` or `GROUPME_BOT_IDS`.

```bash
docker compose -f docker/compose.yml up -d --build
```

Check ingest is up:

```bash
curl http://localhost:8000/healthz
```

### Test bench

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeChatbotTestBench
```

```bash
docker compose up -d --build
```

Open `http://localhost:8010`. It expects the chatbot replay tool on 8001 and the test calendar on 7007, both on this Mac.

## 4. Restart in Docker

Use restart for configuration or code that is already in the image. Use `up -d --build` after changing a Dockerfile or any code the container does not mount.

### Calendar service

A change to `.env` (for example the API key) needs `docker compose up -d <service>`, not `restart`. `restart` does not reread `.env`.

Restart production only:

```bash
cd ~/Projects/python/95calendar
docker compose restart calendar-prod
```

Restart test only:

```bash
docker compose restart calendar-test
```

### Chatbot

Restart the webhook receiver and the agent (picks up `.env` and config changes):

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
docker compose -f docker/compose.yml restart ingest agent
```

The replay container does not mount the source code, so rebuild it after changing `src/chatbot/replay/`:

```bash
docker compose -f docker/compose.yml up -d --build replay
```

Restart everything:

```bash
docker compose -f docker/compose.yml restart
```

### Test bench

The driver reloads on code changes. Restart only after changing `.env`:

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeChatbotTestBench
docker compose restart driver
```

## 5. Logs

Follow logs with `-f`. Stop with Ctrl+C. Add `--tail 200` to start with the last 200 lines.

### Calendar service

```bash
cd ~/Projects/python/95calendar
docker compose logs -f calendar-prod
```

```bash
docker compose logs -f calendar-test
```

```bash
docker compose logs -f --tail 200 calendar-prod calendar-test
```

### Chatbot

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
docker compose -f docker/compose.yml logs -f ingest agent
```

Webhook requests only:

```bash
docker compose -f docker/compose.yml logs -f ingest
```

Agent (the pipeline and model calls):

```bash
docker compose -f docker/compose.yml logs -f agent
```

### Test bench

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeChatbotTestBench
docker compose logs -f driver
```

### Status of all containers

```bash
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
```

## Admin group (questions for the admin and their replies)

When the chatbot is not sure of a message and `clarify_with = "admin"` in `config/policy.toml`, it posts the question and numbered options to a separate GroupMe group, the admin group. The admin replies there, and the chatbot applies the choice after checking the calendar again.

### Setup (once per deployment)

1. Create a GroupMe group with only the admin and the chatbot's bot in it. This group is not the squad chat.
2. Create a bot for that group at dev.groupme.com/bots. Set its callback URL to the same webhook as the squad bot: `https://devo-chatbot.collaborative-calendar.site/webhook?token=<WEBHOOK_TOKEN>` (or `chatbot.` for prod).
3. In that deployment's chatbot `.env`, set:

   ```text
   GROUPME_ADMIN_BOT_ID=<the admin group's bot id>
   GROUPME_ADMIN_GROUP_ID=<the admin group's id>
   ```

4. Recreate the containers so they read `.env`:

   ```bash
   cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
   docker compose -f docker/compose.yml up -d --build agent ingest replay
   ```

### Replying

- The question shows a reference code, for example `Ref 7F3A`, and numbered options. Reply with the number, such as `2`, or with the reference and the number, such as `7F3A 2`. The bare number works only when one question is open.
- `No action` (the second to last number) and `Other` close the question without a calendar change.
- A question expires after 24 hours. A reply after that is refused.
- Only one question is open per squad. A second unclear message for the same squad is not queued. The admin is told, and the message has to be sent again once the first question is settled.

### Checking

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
docker compose -f docker/compose.yml logs -f ingest agent
```

Admin replies that are refused show up in the ingest log with their status (for example `invalid_option` or `closed_or_unknown`). The trace for each admin choice is in the replay tool at `http://localhost:8001`.

## Weekly admin summary

Once a week, the chatbot writes a plain-text summary of the admin's questions, answers, command readings and model spend to a log file. It contains counts and reference codes only, never message text.

Run it by hand:

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
.venv/bin/python -m chatbot.reports.weekly --days 7
```

It appends to `logs/weekly-summary.log` (set `WEEKLY_LOG_PATH` to write elsewhere). It runs every Monday at 08:00. This line is installed in the crontab, and its output goes to `logs/weekly-cron.log`:

```text
0 8 * * 1 cd /Users/george.nowakowski/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot && .venv/bin/python -m chatbot.reports.weekly --days 7 >> logs/weekly-cron.log 2>&1
```

The job needs Docker running (the test database is on it) at 08:00 on Mondays. The summary flags any day whose admin model spend went over the threshold in `config/llm.toml`.

## Known gaps

1. **Tunnels.** The devo calendar and devo chatbot tunnels are running. The prod tunnels are set up in section 6 but not yet confirmed running.
2. **GroupMe webhook URLs.** Both bots' callbacks point at the Cloudflare hostnames. ngrok has been removed from the compose file.
3. **Uncommitted work.** The calendar repo and the chatbot repo both have local changes that are not on GitHub. The chatbot's replay branch and admin-message code are also uncommitted.
4. **Admin replies are built but not yet tested live.** The admin group, the numbered reply and applying the chosen option are in place. Test with a real unclear message before relying on it.
5. **Clients do not send the calendar key yet.** The calendar now refuses calls without `X-API-Key`. The chatbot and the test bench still need that header added where they call the calendar. Until then, their calendar calls fail with `401`.

## 6. Set up the Cloudflare tunnels

Each environment has its own tunnel, created on the machine that runs that environment. Each tunnel has its own token. Hostname routing is set in the Cloudflare dashboard, not in the compose files.

### 6a. Calendar tunnel (on the machine that runs the calendar)

1. In the Cloudflare dashboard, go to **Zero Trust, Networks, Tunnels, Create a tunnel** (Cloudflared connector).
2. Name it `calendar-devo` on the devo machine, or `calendar-prod` on the prod machine. Copy the token from the install command (the part after `--token`).
3. Add the token to that machine's `~/Projects/python/95calendar/.env`:

   ```text
   CLOUDFLARE_CALENDAR_TUNNEL_TOKEN=<token>
   ```

4. On the tunnel's **Public hostname** tab, add the hostname for that machine:

   | Machine | Subdomain | Domain | Service | URL |
   |---------|-----------|--------|---------|-----|
   | devo | `devo-calendar` | `collaborative-calendar.site` | `HTTP` | `calendar-test:8000` |
   | prod | `calendar` | `collaborative-calendar.site` | `HTTP` | `calendar-prod:8000` |

### 6b. Chatbot tunnel (on the machine that runs the chatbot)

5. Create a second tunnel, named `chatbot-devo` on the devo machine or `chatbot-prod` on the prod machine. Copy its token into that machine's chatbot `.env` as `CLOUDFLARE_CHATBOT_TUNNEL_TOKEN`.
6. Add its public hostname:

   | Machine | Subdomain | Domain | Service | URL |
   |---------|-----------|--------|---------|-----|
   | devo | `devo-chatbot` | `collaborative-calendar.site` | `HTTP` | `ingest:8000` |
   | prod | `chatbot` | `collaborative-calendar.site` | `HTTP` | `ingest:8000` |

### 6c. Start the connectors

Start only the connector on each machine. These commands start the tunnel and what it needs, and nothing else.

```bash
cd ~/Projects/python/95calendar
docker compose up -d cloudflared
```

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
docker compose -f docker/compose.yml --profile public up -d cloudflared
```

On the calendar machine, the instance behind the tunnel must already be running (`calendar-test` on devo, `calendar-prod` on prod).

### 6d. Check and point GroupMe at it

7. Check the public addresses for the machine you set up:

   ```bash
   curl https://devo-calendar.collaborative-calendar.site/health
   ```

   ```bash
   curl https://devo-chatbot.collaborative-calendar.site/healthz
   ```

   For prod, use `calendar.` and `chatbot.` instead.

8. Set the GroupMe bot's callback URL at dev.groupme.com/bots: `https://devo-chatbot.collaborative-calendar.site/webhook?token=<WEBHOOK_TOKEN>` for the devo bot, `https://chatbot.collaborative-calendar.site/webhook?token=<WEBHOOK_TOKEN>` for the prod bot.

### 6e. Test the public calendar with the key

Without the key, the public calendar refuses every call except `/health`:

```bash
curl -i "https://devo-calendar.collaborative-calendar.site/?action=get_schedule_day&date=20251110"
```

Expect `401`. With the key it should work:

```bash
curl -H "X-API-Key: <devo key>" "https://devo-calendar.collaborative-calendar.site/?action=get_schedule_day&date=20251110"
```

For prod, use `calendar.` and the prod key. Keep prod checks to the read-only calls above.

Keep `CLOUDFLARE_*` tokens out of git. `.env` is git-ignored.
