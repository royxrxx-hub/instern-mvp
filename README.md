# instern

**A WhatsApp bot that sends Hong Kong university students 1–3 internships that fit their CV, before the deadlines close.**

Students message the bot, share their CV (PDF, Word or photo) and say what roles they want. instern
pulls Hong Kong roles from about 30 employers' public job feeds, uses Claude to read each posting and
score how well it fits, and sends at most one short digest a day, with a reminder the day before a role closes.

**Status: shut down in Dec 2026.** I built and tested this MVP end to end on a real phone in Nov 2026
(28 live Hong Kong roles found on the first search). Talking to students and researching the market
showed a small market with an existing competitor, so I stopped rather than keep building.
<!-- TODO Roy: add a link to the LinkedIn post about shutting it down -->

<!-- TODO Roy: add a screenshot of a real WhatsApp digest, e.g. ![A digest in WhatsApp](docs/digest.png) -->

**Built with:** Python, FastAPI, SQLite, WhatsApp Cloud API, Claude API, httpx and BeautifulSoup. Tested with pytest (34 tests).

## What's in this repo

This is the phase 0.1 version: about 30 employers, forwarded links, and seven chat commands.

## Try it now (no keys needed)

```bash
uv sync
uv run python -m instern.simulate --fake-llm --seed
```

You play the student in the terminal. `--fake-llm` swaps Claude for keyword rules and `--seed` loads
fictional roles, so it runs offline. `demo_script.txt` plays a full journey:

```bash
uv run python -m instern.simulate --fake-llm --seed --db demo.db --script demo_script.txt
```

Run the tests with `uv run pytest`.

To see how digests look on a real phone, `uv run python scripts/force_digest.py 1` (or 2, 3) sends
fictional roles to whoever last messaged the bot. Run `--cleanup` afterwards.

Where things stand right now, what they cost and what's left: [STATUS.md](STATUS.md).

## Use Claude for real

Put `ANTHROPIC_API_KEY` in `.env` (or run `ant auth login`), then drop `--fake-llm`. Claude reads CVs
(PDF, Word or photo), extracts each posting, scores fit, and understands free-text replies. It runs
`claude-opus-5-5` at low effort, with server-side refusal fallback turned on. Change the model with
`INSTERN_MODEL`.

Search the real employer feeds in `employers.yaml` once:

```bash
uv run python -m instern.scheduler --once
```

## How it maps to the plan

| Plan | Code |
| --- | --- |
| Two questions, confirmation, work-rights tap | `bot.py` (`state_*`, `confirm`, `finish_onboarding`) |
| Raw CV deleted once the profile is confirmed; sensitive fields never extracted | `bot.finish_onboarding`, `llm.CV_SYSTEM` |
| Commands: more, save, saved, not, pause, STOP, delete | `bot.state_active`; keywords first, Claude only as fallback |
| "save 2" uses the message the student replied to | `bot.find_role` (WhatsApp reply context) |
| Hard filters, 50/25/25 score, 0.55 floor | `matching.py` |
| Sending rule, one message a day, quiet hours 11pm–8am | `matching.decide` |
| Four deadline formats, headcount, recruiter line, short links | `render.py`, `/j/{code}` in `app.py` |
| Normal message inside 24 hours, template outside | `outbox.deliver` |
| Reminder the day before close, asking "Did you apply?" | `outbox.send_due_reminders` |
| Job search as a logged, repeatable process | `ingest.run_ingest` (every run saved in `runs`) |
| A person reviews every digest in the first weeks | `INSTERN_REVIEW_MODE=1`, page at `/admin?token=…` |

## Going live on WhatsApp

1. Create the Meta business portfolio and WhatsApp number, then fill the `WHATSAPP_*` values in `.env`.
2. Run `uv run uvicorn instern.app:app --port 8000` behind HTTPS and set the webhook to `/webhook`.
3. Submit these templates (marketing for digests, utility for the reminder). Quick-reply buttons are
   part of each template; the code sends their payloads.

   `instern_digest_3` with buttons Save 1, Save 2, Save 3:
   ```
   {{1}}, {{2}} new matches

   *{{3}}*
   {{4}}
   ⏳ {{5}}
   🔗 {{6}}

   *{{7}}*
   {{8}}
   ⏳ {{9}}
   🔗 {{10}}

   *{{11}}*
   {{12}}
   ⏳ {{13}}
   🔗 {{14}}

   Reply save 1, more, or pause
   ```
   `instern_digest_2` (buttons Save 1, Save 2, More) is the same with two listings. A single role
   uses `instern_alert` instead; see [WHATSAPP_SETUP.md](WHATSAPP_SETUP.md), which also covers the
   webhook and a permanent token. `instern_reminder` with buttons Applied, Not yet, Skipping:
   ```
   ⏰ *{{1}}* at {{2}} closes tomorrow.
   🔗 {{3}}

   Did you apply?
   ```
4. Run the scheduler every 15 minutes: `uv run python -m instern.scheduler`.

## Not done yet

- **Government vacancies:** the Civil Service Bureau list is a web app, so there's no plain listing
  URL yet. Add one as a `page` entry in `employers.yaml` once found.
- **Employers:** 28 of about 30. The first real search on 25 Nov 2026 added 28 Hong Kong roles.
  9 Workday employers were rate-limited (429) and need a slower, retrying fetch. HKT's page
  returned none and needs a better URL. Headcounts are blank and brand tiers are placeholders
  until someone fills them by hand.
- **Real Claude calls and the WhatsApp channel were tested on 25 Nov 2026** on the test number:
  onboarding with and without a CV, and digests with 1–3 roles. Templates, reminders and a real match
  reaching a student are still untested. See [STATUS.md](STATUS.md) for current state, costs and
  the full list of open issues.
- **Deferred by the plan:** opening-soon calendar, `watch`, `time`, `roles` and `update cv` commands,
  WhatsApp Flows, and Postgres (SQLite is fine for 10 students).
