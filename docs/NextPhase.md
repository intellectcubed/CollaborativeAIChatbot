# Next phase: outstanding items

Status at the end of the admin-conversation build. Source: `docs/AdditonalChatbotRefinement1.md` and the decisions made since.

Test suites at this point: chatbot 407 pass (one known failure, see 9.1); calendar and test bench pass, with the calendar command tests needing Google credentials.

## 1. Testing first (not yet done live)

Nothing below has been run against the live stack yet. Work through these before building more.

1. Unclear test message through the replay tool. The question should appear in the admin group, and the replay Admin tab should show it.
2. Admin replies `REF 2` (Other), then a command, then YES. Check the calendar change in the test sheet.
3. "Is 34 scheduled tomorrow?" should be answered with no YES asked.
4. Weekend cases: a squad on both shifts should be asked, a squad on one shift should not.
5. Human-mode batch run: the line should wait for the answer, then carry on. Check the timeout and Stop.
6. Regression-mode batch run: the question is recorded and the batch moves on.
7. Replay Admin tab and test bench Admin tab: check the layout in a browser. Neither has been viewed yet.
8. Weekly summary: the first Monday run is due. Check `logs/weekly-cron.log` afterwards. The cron job needs Docker running at 08:00.
9. GroupMe formatting: check whether line breaks, bold and other formatting survive a real bot post. Only line breaks are assumed to work.

## 2. Admin conversation: decisions and gaps

1. **No reply means YES.** The spec says a command with no reply is applied. This needs a wait time, and no default has been chosen. Silent application of a calendar change is the risk, so the window must be a deliberate choice. A scheduled check is needed, since the agent only runs when a message arrives.
2. **Excerpts with several questions open.** The list shows the pending command, not an excerpt of the question as the spec asks.
3. **Options when the model fails.** The spec asks for options where possible. Currently the admin is only asked again with the format.
4. **Ad-hoc commands need YES.** The spec's example for `NoCrew 34 tonight` does not say whether it needs confirmation. The build asks for it. Confirm.
5. **Admin text goes through the PII filter.** The spec said to skip it. The trace store only accepts redacted text, so the filter is in place as a safety net. Confirm that this is acceptable.
6. **Admin commands bypass the sender-squad check.** The admin names the squad, so a command for another squad is allowed. Confirm.
7. **Admin model budget.** The threshold only warns. Decide whether it should also stop admin model calls above a hard limit.
8. **Conversation expiry.** A pending command or YES expires with its question after 24 hours. Confirm the expiry is right.
9. **Documentation.** The runbook does not yet describe the admin commands, their forms, or the YES rules. Add a section for the admin.

## 3. Self-healing agent (next phase)

From the spec, sections 5 and 7. Decided: prompt changes go through a GitHub PR, the repo owner approves, and nothing changes in production directly.

1. **Separate worker, not part of the pipeline.** It runs on a schedule and reads the logs forensically. It can read the trace store and the case table, and it cannot write to the calendar.
2. **Recording overrides.** Each "Other" choice, its command, and each "No action" is a labelled example of a wrong suggestion. The data is already in the store.
3. **Labelled cases table.** Decide the schema: the context (multi-turn), the proposed options, the label (the chosen option or the command), the status (draft, labelled, retired), and who labelled it. Drafts are created automatically; a person labels them.
4. **Replay service owns the case endpoints.** Agreed: it already connects to Postgres, so no new credentials are needed. The workbench calls the replay API, not the database.
5. **Seed the cases.** Import `test_cases/labeled_examples.csv` once. First check that its text is redacted. Export the table back to CSV so a prompt change shows up as a reviewable diff. Confirm that the CSV stays the reviewable copy.
6. **Regression runner.** Replays each case through the prompts and compares the result with its label. Also replays past overrides.
7. **Production regression run.** Runs in dry-run mode only, so it never writes to the calendar. Its results are stored separately from the live case table.
8. **Change rule.** A prompt change is proposed only if no case that passes today fails, and the target cases pass.
9. **PR generation.** A separate job, not a container that holds the prompt files read-write. It opens a PR on GitHub with the change, the cases it fixes (by reference, not quoting message text), and the regression results. Nothing deploys without the owner's approval.
10. **Monitor input.** Redacted text only, checked before it leaves the chatbot. Remember that the model already sees redacted text in the live path.
11. **Limits.** Must not touch `config/policy.toml` or other safety settings. The admin spend threshold applies to the monitor too.
12. **Phasing.** Start with recording and the weekly summary (done). Then the case table, the regression runner, and finally PR generation once the evaluations are trustworthy.

## 4. Production

1. **Chatbot tunnels.** The calendar tunnel for devo is set up. Check the chatbot's devo tunnel and the prod tunnels for both services.
2. **GroupMe callback URLs.** Each bot's callback should point at its environment's webhook. Check both.
3. **Admin group in prod.** Create the prod admin group, its bot, and the prod `.env` values. Dev and prod must not share them.
4. **Production database.** The trace store, cases and weekly summary all currently use the test database. Decide how production data is stored and kept apart.
5. **Calendar API key.** The calendar now requires `X-API-Key`. Confirm that every client sends it: the chatbot (`CALENDAR_HEADERS`) and the test bench driver. The test bench's calendar calls have not been checked.
6. **Calendar repo.** Redeploy `calendar-test` and `calendar-prod` with their keys set. Note that the calendar repo has other uncommitted changes.

## 5. Git and repositories

1. **Chatbot.** The branch `feature/replay-prompts-tab` has the earlier PR (#6) plus a large set of uncommitted changes: admin group, admin conversation, reports, prompts and tests. Split these into sensible branches and PRs.
2. **GroupMe work.** The GroupMe channel and config files were uncommitted when this work started. They are not in any PR yet.
3. **Test bench.** Its batch modes, Admin tab and README section are uncommitted.
4. **Calendar.** The API key check, the named tunnel compose change and the `depends_on` removal are uncommitted.
5. **Diagrams.** `chatbot-to-human.png` still shows the old labels and the email addresses. Re-export it from the `.excalidraw` source, then commit.

## 6. Documentation

1. Runbook: add the admin conversation (section 2.9), the weekly summary (done), and the test bench's admin modes (done in the test bench README).
2. Calendar `DOCKER.md` and `docs/api.md`: describe the `X-API-Key` requirement.
3. Spec `AdditonalChatbotRefinement1.md`: update it for the decisions in section 2 once they are made.

## 7. Known gaps and test failures

1. **`test_the_committed_policy_file_is_a_dry_run`** fails because `config/policy.toml` is set to `mode = "live"`. This is a known failure, left on purpose. Decide whether the test should change or the policy should.
2. **Calendar command tests** (`tests/test_calendar_commands.py`) need Google credentials, and error without them.
3. **`tests/test_apig.py`** needs `boto3`, which is not in the calendar venv.
4. **Formatting.** Bold text is not supported by the bot post API, as far as the docs show. Test before relying on it.
5. **Polls.** Not used. GroupMe polls are group-only and the vote path is unverified. Revisit only if a test shows votes reach the webhook.
6. **Admin replies in the test system.** Test replies are marked as replays, so their results stay in the test system. Confirm with a real run that nothing from a test reaches the real admin group.
