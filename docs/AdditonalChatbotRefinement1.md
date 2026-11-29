# New chatbot changes

## 1. Question delegated to a human admin: confirmation step

When the chatbot is unsure, it asks the admin a question with numbered options. "Other" is always the last option.
When the admin picks "Other", the chatbot asks for a command, shows it back, and applies it only after a YES.

```
[bot -> admin]
Ref ADC8. Unclear message from Member-5 (squad 34): "we're short tonight, not sure about the hours"
What is the correct course of action?
Question for the sender: It looks like you are asking about a change on Tuesday 2026-11-24, but squad 34 is not on the schedule then (scheduled: 35, 43). Did you mean a different day?
No specific calendar change was worked out. Please check the message in the group chat.
1. No action
2. Other (please specify)
Reply with the number, for example 'ADC8 1'. The question expires in 24 hours.

[admin reply]

ADC8 2
```

The bot closes the question, then asks for the command:

```
[bot -> admin]
Reply with the command, in the form: <date> <command> <squad> <start> - <end>
(for example: NoCrew 34 1800 - 0600, or 11/30 NoCrew 43 1900 - 0600)

[admin]

NoCrew for 35 on 11-25.
```

The bot turns it into a calendar command and shows it back:

```
[bot -> admin]

I'll call NoCrew for squad 35, 2026-11-25, 1800-0600. Reply YES to apply.
```

Nothing changes until the admin confirms.

### Confirmation rules

- **No reply means YES.** If the admin doesn't answer the confirmation, the command is applied. This applies to commands that change the calendar.
- **One question open:** "Yes" or "Y" is enough.
- **More than one question open:** the bot lists each open question with its reference code and a short excerpt from the question. The admin then replies with the reference and "Yes" or "Y", for example `ADC8 Y`.
- Read-only questions (section 4) need no confirmation.

## 2. Admin loop: programmatic and LLM interpretation of "Other"

The chatbot posts numbered options with a reference code (for example `ABC8`). The admin replies with the reference and the number, for example `ABC8 2`, and the chatbot handles option 2.

When the admin picks "Other" (always the last option), a command is expected. Commands have this form:

`<date> <command> <squad> <start> - <end>`

Examples:
- `Tonight NoCrew 34 1800 - 2000`
- `11/30 NoCrew 43 1900 - 0600`
- `get tonight`

**Parsing order:**
1. Try to parse the command programmatically first, with regular expressions. Ignore case and extra spaces.
2. If that fails, call the LLM to interpret the text (section 3).
3. Whatever the result, it must pass the same checks as any other calendar change.

**Command names.** The bot accepts these as the same command:
- `AddCrew` and `AddShift`
- `GetShift` and `Get`

**Date.** A missing date means the current day (for example, `NoCrew 34 1800 - 0600` applies to today).

**Example interaction:**

```
[chatbot]
Ref ADC8. Unclear message from Member-5 (squad 34): "we're short tonight, not sure about the hours"
What is the correct course of action?
Question for the sender: It looks like you are asking about a change on Tuesday 2026-11-24, but squad 34 is not on the schedule then (scheduled: 35, 43). Did you mean a different day?
No specific calendar change was worked out. Please check the message in the group chat.
1. No action
2. Other (please specify)
Reply with the number, for example 'ADC8 1'. The question expires in 24 hours.

[Admin]
ADC8 2

[chatbot]
Reply with the command, in the form: <date> <command> <squad> <start> - <end>
(for example: NoCrew 34 1800 - 0600)

[Admin]
NoCrew 34 1800 - 0600

[chatbot]
I'll call NoCrew for squad 34, 2026-11-24, 1800-0600. Reply YES to apply.
```

## 3. LLM interpretation of the admin's command

**System prompt:** explain what the group chat represents (squads, shifts, the calendar). Explain the expected command form: `<date> <command> [NoCrew, AddCrew, GetShift] <squad> <start> - <end>`, with the synonyms from section 2.

**User prompt:** the text the admin posted, with no other squad chat.

Turning free text into a command needs a model call. The output must pass the same checks as any other change: squad, date, hours, shift and calendar.

**Failure.** If the LLM can't produce a valid command, the chatbot asks the admin again and offers options where it can. It does not guess.

**Budget.** The admin's command interpretation has its own budget threshold, separate from the per-message budget. Going over it raises a warning. Excessive admin use is investigated by a person.

## 4. Admin rules: dates, shifts and whole-shift commands

**Whole shift.** A command with a date (relative or absolute) and no hours refers to the whole shift.

**Shifts.** On weekdays there is one shift, night (1800-0600). On Saturday and Sunday there are two: day (0600-1800) and night (1800-0600).

**Deciding an unspecified time.** When a squad says it won't have a crew and gives no date, the bot checks the current day:
- If the squad is scheduled only for the day shift, or only for the night shift, there is no ambiguity. The bot applies NoCrew to that shift.
- If the squad is scheduled for both the day and the night shift, the bot asks the admin which one.

**Scheduled check.** Before applying NoCrew with no hours given, the bot checks that the squad is on the calendar for that shift. The hour is the smallest unit of the schedule, so the check is only that the squad is scheduled. If it is, NoCrew applies to the whole shift. If it isn't, the bot asks the admin to clarify, for example: `34 is not scheduled for tonight, did you mean a different day?`

## 5. Unsolicited ad-hoc requests from the admin

```
[admin]
NoCrew 34 tonight
```

The bot reads this as NoCrew for squad 34 tonight, for the whole shift. It applies section 4's checks first. If the squad is not on the calendar, the bot asks the admin to clarify rather than guessing.

The admin can also ask a question. These are read-only:

```
[admin]
Is 34 scheduled for tomorrow?
```

The bot looks up the calendar and replies with the answer, without changing anything. Admin questions use a separate intent from change commands, so a question can never be mistaken for a change.

## 6. Admin messages and PII

The admin does not post personal information. The chatbot may assume this and does not run the PII filter on admin messages.

## 7. Self-healing agent (separate worker)

Each override (the proposed options, the one the admin chose, and any "Other" command) is a labelled example of a wrong suggestion. These are recorded as redacted data only.

**How it runs.** The self-healing agent is a separate worker, not part of the live pipeline. It does not run in real time. It runs on a schedule and works forensically through the logs of past interactions. It can read the trace store and the case table. It cannot write to the calendar.

**Testing before any PR.** A prompt change is checked against the labelled cases and against past overrides. A PR is opened only if the change improves the results without breaking any case that passes today.

**What "improves without breaking" means.** No case that passes today may fail, and the target cases must pass.

**Limits:**
- The agent must not touch `config/policy.toml` or other safety settings.
- 911 call details must never reach an LLM. The monitor works only on redacted data.
- A prompt change always goes through a GitHub PR, reviewed and approved by the repo owner. It never takes effect in production directly.

**Phasing.** Start with recording, and a weekly summary written to a log. Add PR generation once the evaluations are trustworthy.

## 8. Weekly summary

The weekly summary is written to a log file. It is not sent to the admin group or the workbench.
