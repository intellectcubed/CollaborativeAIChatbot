# Live test plan: the admin conversation

How to test the admin conversation against the running stack. Work through the parts in order. Each test says what to do, what you should see, and what to record.

## What is safe to run, and what is not

- **Part A (replay tool and workbench):** nothing reaches GroupMe. Questions go to the replay outbox and the Admin tabs. The calendar changes are written to the **test** sheet, because the chatbot's calendar is the test calendar on port 7007.
- **Part B (the real admin group):** one live message posts to the **real** admin group. Do Part B last, and only once Part A passes.
- **Nothing in this plan touches the production calendar (8007).** If you see port 8007 in a log during a test, stop and check your settings.

Use a test squad, date and sender that you are happy to change on the test sheet. Keep a note of the squad and date you use, so you can put the test sheet back afterwards.

## Part 0: preflight

Run these before any test.

1. **Containers are up:**

   ```bash
   cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
   docker compose -f docker/compose.yml ps
   ```

   Expect `ingest`, `agent`, `replay`, `queue` and `postgres` to be `Up`, and `postgres` to be `healthy`.

2. **Calendar test instance is up and requires the key:**

   ```bash
   curl http://localhost:7007/health
   curl -i "http://localhost:7007/?action=get_schedule_day&date=20261125"
   ```

   The first should return healthy. The second should return `401` without the key.

3. **Admin mode is on:** `config/policy.toml` should show `clarify_with = "admin"`, and `mode` should be `live` only if you want writes to the test sheet. Note the value of `mode` before you start.

4. **Admin settings in the chatbot `.env`:** `GROUPME_ADMIN_BOT_ID` and `GROUPME_ADMIN_GROUP_ID` must be set (needed for Part B only). Check with:

   ```bash
   grep -c "^GROUPME_ADMIN_GROUP_ID=." .env
   ```

   Prints `1` when set.

5. **Test workbench is up:** open `http://localhost:8010`. The Admin tab should load.

6. **Weekly summary and admin spend are readable:** open `http://localhost:8001`, go to the Admin tab, and check the line at the top shows the admin model spend against its threshold.

Record: the `mode` value, and the results of steps 1 to 6.

## Part A: replay tool and workbench (no GroupMe)

A test message is sent from a roster member through the replay tool. The chatbot treats it as a replay: its questions go to the replay Admin tab, and admin answers come from the Admin tab.

Find a test member and date:
- A member of a squad that is **scheduled on the test sheet** for the date you choose.
- Note the squad and date, and whether the squad has both a day and a night shift that day (a weekend date is useful for T5).

### T1: an unclear message raises a question

1. Open the replay tool at `http://localhost:8001`, Send a message from that member. Use a clearly unclear message, for example: `we're short tonight, not sure how long`.
2. Open the replay **Admin** tab and press Refresh.

Expect:
- A new question with a reference code (for example `ADC8`), listed with its options, and "No action" and "Other" as the last two.
- In the trace, the outbox row for the question has channel `replay`. Nothing is sent to the squad chat.
- The admin-group post does **not** appear (test messages never reach the real admin group).

Record: the reference code, the options listed, and the outbox channel.

### T2: No action closes the question

1. In the workbench **Admin** tab (`http://localhost:8010`), choose the question from T1, set the option to the **No action** number, and press Send answer.

Expect: the question's status becomes `no_action` on the replay Admin tab. No calendar change. The reply appears in the Replies table with status `enqueued`.

### T3: Other, then a command, then YES

This needs a free-text command, which arrives through the admin group. It is tested in **B3** (Part B). In Part A, check only that the Other choice opens the command prompt: answer the T1 question with the Other number, and expect its status to become `other` on the replay Admin tab.

### T4: no open question is refused cleanly

1. Send a number on the Admin tab for a reference that does not exist, for example `ZZZZ` option `1`.

Expect: status `closed_or_unknown`, and no trace is queued. The Replies table records it.

### T5: a squad that is not on the calendar that day is asked about

1. Use a squad that is **not** scheduled on the test sheet for the date, in a replay message. Send it.

Expect: the question's text says the squad is not scheduled on that day, and asks whether the admin meant a different day. (This check runs before the model.)

### T6: a weekend squad on both shifts is asked which

1. On a weekend date where the squad is on both day and night, send an unclear message.

Expect: the question asks the admin to reply with the hours (day or night) when the command is given.

### T7: batch runs in the workbench

Use the **Batch** tab in `http://localhost:8010`, with a small batch file containing one or two unclear messages.

**Regression mode:** set "Admin questions" to `Regression: record and continue`, and run.
Expect: each line shows `admin: question recorded`, and the batch moves on at once.

**Human mode:** set "Admin questions" to `Human: wait for the admin's answer`, with a wait of 3 minutes.
1. Run the one line.
2. Expect the line to show `waiting for the admin's answer` and the batch to stop there.
3. Open the workbench **Admin** tab, answer the question with the No action number.
4. Expect the line to become `done` with `answered: no_action`, and the batch to carry on.

**Human mode timeout:** repeat with a 1-minute wait, and do not answer.
Expect the line to show `timeout`, and the batch to carry on after one minute.

**Stop:** repeat the human run and press Stop while the line waits. Expect the line to show `skipped`.

Record: each line's status, and the time the wait took.

### T8: admin spend warning

1. Open the replay LLM settings (`LLM settings` button at `http://localhost:8001`). Set `admin_per_day_usd` to `0.00`, and save.
2. Send an admin command the parser cannot read in the admin group (see B6). Spend only appears after a model call, so this check needs one.
3. Check the replay Admin tab. Expect the line at the top to say `OVER THRESHOLD: investigate admin use`, once any admin model call has been made.
4. Put the threshold back to `1.00`, and save.

Record: whether the warning appeared, and the value you restored.

### T9: the weekly summary

```bash
cd ~/Projects/GratitudeDrivenAICohort2026/CollaborativeAIChatbot
.venv/bin/python -m chatbot.reports.weekly --days 7
tail -20 logs/weekly-summary.log
```

Expect a block headed `Admin summary`, with the counts from the tests above, and no message text in it.

## Part B: the real admin group (one live message)

Only do this when Part A passes. This posts to the **real** admin group, and the group's members will see it.

Before starting:
- Tell the admin group members that a test is running, so nobody answers an unexpected question.
- Use a squad and date you are happy to change on the test sheet. The calendar is still the test sheet.

### B1: a live unclear message posts only to the admin group

1. From a real squad member's GroupMe account (in the squad group, which is real), send an unclear message, for example: `we're short tonight, not sure how long`.
2. Watch the ingest and agent logs:

   ```bash
   docker compose -f docker/compose.yml logs -f ingest agent
   ```

Expect:
- The question appears **in the admin group**, with a reference code and the options.
- **Nothing** appears in the squad group. (The chatbot never writes to the squad chat in admin mode.)
- The question shows in the replay **Admin** tab with the same reference.

Record: the reference code, and confirm the squad group stayed silent.

### B2: a numbered reply in the admin group

1. In the admin group, reply `REF 1` (or the option you want), using the reference from B1.

Expect: the reply is logged as `enqueued` in the ingest log, and the agent applies the choice. The result appears in the admin group.

### B3: Other, then a command, then YES (the full conversation)

1. Start a new unclear message (B1 again), and in the admin group reply `REF <Other number>`.
2. Expect a prompt for the command in the admin group, naming the reference if more than one question is open.
3. Reply with a command, for example: `NoCrew 35 11/2 1800 - 2100`. (Use a squad and date that are scheduled on the test sheet.)
4. Expect: `I'll call NoCrew for squad 35, 2026-11-02, 1800-2100. Reply YES to apply.`
5. Reply `Y`.
6. Expect: the result in the admin group, and the test sheet changed for that squad and shift.

Check the test sheet by hand, and put it back afterwards.

### B4: read-only question

1. In the admin group, ask: `Is 35 scheduled Monday?` (use a real day from the test sheet).

Expect: an answer with the squad's hours. No YES is asked, and nothing changes on the sheet.

### B5: ad-hoc command

1. In the admin group, send: `NoCrew 35 tonight` (on a night the squad is scheduled on the test sheet).

Expect: the confirmation with the whole night shift (1800-0600) and a request for YES. Reply `Y` only if you want the change made.

### B6: a command the parser cannot read (model fallback)

1. Start an unclear message, reply `REF <Other>`, then reply with free text: `can we cover 35 tonight from six to eight?`

Expect: the model reads it, and the confirmation shows `NoCrew 35 1800-2000` (or the times the model read). Check the agent log for an `llm:admin` step.

### B7: formatting

1. Look at the admin group messages. Check whether the line breaks show, and whether anything written as `**bold**` shows as bold or as the stars.

Record: what you see. The plan assumes plain text with line breaks.

### B8: several questions open

1. Raise two unclear messages in different squads, so two questions are open.
2. In the admin group, send `Y` on its own.

Expect: a list of the open reference codes with an excerpt of each, asking for the reference.
3. Reply `REF Y` for one of them. Expect that one to apply.

## What to report back

For each test, note:
- **Pass, fail, or blocked**, and the reason if blocked.
- What you actually saw, copied exactly where it's text (the admin group message, the workbench status line).
- Any log lines you did not expect (copy them from `docker compose -f docker/compose.yml logs`).
- For any failure, the reference code and the time, so the trace can be found.

Send the results back and we'll fix what fails.

## Not covered by this plan

- **The no-reply YES window** (not built).
- **Expired questions** (24 hours; check them later from the replay Admin tab, or set a shorter expiry in a test).
- **The production environment** (not tested here).
- **The self-healing agent** (next phase).
