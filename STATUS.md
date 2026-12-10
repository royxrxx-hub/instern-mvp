# instern status

Last updated 25 Nov 2026, about 3pm HKT.

## Where things run

During the pilot, everything ran on the founder's laptop.

| Piece | How it runs |
| --- | --- |
| Web server (webhook, short links, review page) | `uv run uvicorn instern.app:app --port 8002` in a Terminal tab |
| Public address | Cloudflare quick tunnel → port 8002 (`cloudflared tunnel --url http://localhost:8002`) |
| Meta webhook | Callback `…trycloudflare.com/webhook`, field `messages` subscribed, app **published**, app subscribed to the test WhatsApp account |
| WhatsApp number | Meta test number (IDs kept in `.env`, not in the repo) |
| Database | `instern.db` (SQLite). `real.db` and `simulator.db` are old simulator files |
| Scheduler | **Not running.** Run it by hand: `uv run python -m instern.scheduler --once` |
| Claude | `claude-opus-5-5`, low effort, server-side refusal fallback on |

Things to know:
- **The Mac must stay awake** with both tabs running. When it sleeps, the bot stops answering.
- **The tunnel address changes** whenever cloudflared restarts. Then update the Meta Callback URL and
  `INSTERN_LINK_BASE` in `.env`, and restart the server.
- **The WhatsApp token is temporary** (about 24 hours). Make a permanent one with
  [WHATSAPP_SETUP.md](WHATSAPP_SETUP.md) section 4.
- **Stale processes:** older servers on ports 8000 and 8001, each with its own tunnel, were still running and
  should be stopped (`lsof -iTCP:8000 -iTCP:8001 -sTCP:LISTEN` to find them).
- **Fixed setup issues:** Meta delivered no real messages until the app was published *and*
  subscribed to the WhatsApp account. Both are now done; see
  [WHATSAPP_SETUP.md](WHATSAPP_SETUP.md) section 3.

## What's been tested on a real phone (25 Nov)

- **Webhook:** the handshake, signature checks, real inbound messages and button taps all work.
- **Onboarding without a CV:** roles in free text, then "no cv", then major and year typed, then confirm,
  then work rights. Claude handled each step.
- **Onboarding from a real CV (PDF):** Claude read it correctly, including university, major,
  graduation year, skills and experience. The raw CV was deleted after confirming.
- **Digest rendering with 1, 2 and 3 roles:** forced with `scripts/force_digest.py`, sent as normal messages
  inside the 24-hour window. All deadline formats (date, rolling, not listed), the recruiter line,
  Save and More buttons, and short links rendered correctly.
- **Not tested yet:** the template path (outside 24 hours, needs approved templates), reminders,
  the review page with a real digest, and a real match reaching a student.

## First real job search (25 Nov, 06:53–06:58 UTC)

- 28 Hong Kong roles added: 13 finance, 7 quant, 2 software, 2 operations, 2 civil/structural, 1 product,
  1 investment banking. 12 have exact deadlines, 15 have none listed, 1 is rolling.
- **9 Workday employers failed with `429 Too Many Requests`:** Citi, Morgan Stanley, Manulife,
  NVIDIA, BlackRock, State Street, Sun Life, Mastercard and LSEG.
- **32 student postings were read by Claude and then dropped,** most likely as non-HK: Binance 22,
  Bybit 5, Tower 3, Jane Street 2.
- HKT's page still yields nothing.

**Real-CV tester result: "no good matches", which was correct.** The profile still had software-only roles
left over from the earlier no-CV test. The one software internship (IMC) is for 2028 graduates
and the tester graduates in 2030. The CV reads as product/design, and the closest role (OKX Junior PM)
is a graduate job. So no role passed the hard filters, and Claude scored nothing.

## Costs (estimates from the code; the app doesn't log token usage yet)

Claude Opus 5.5 is $4 per million input tokens and $20 per million output tokens.

| Item | Cost |
| --- | --- |
| Reading a new feed posting | ~$0.04, once |
| First full search | ~$3–4 |
| Reading a page source | ~$0.12–0.16 per read. Now skipped when the page is unchanged (fixed 25 Nov) |
| Onboarding a student, including a CV | ~$0.05 |
| First fit scoring against ~65 roles | ~$0.25–0.30, then cents |
| **Ongoing waste:** the 32 dropped postings are re-read every run | ~$1.30 per run, ~$5/day at 4 runs/day, until fixed |

WhatsApp: replies inside the 24-hour window and messages on the test number are free. Template
digests (marketing) and reminders (utility) cost a per-message fee once live; check Meta's rate
card for Hong Kong numbers. Hosting is currently $0.

## Open issues, most important first

1. **Workday rate limiting:** 9 of the biggest employers are missing. Add a pause between requests
   and retry on 429.
2. **Dropped postings are re-read every run:** remember every posting Claude has read, kept or
   not, so each is paid for once.
3. **No `roles` command:** students can't change the roles they want after onboarding (deferred by the
   plan). The tester's profile still says software only.
4. **Early-year students get almost nothing:** most HK internships target students one or two years from
   graduating. Consider first-year programmes and insight days, or say so clearly in onboarding.
5. **No token usage logging:** record `response.usage` per call so costs are measured, not estimated.
6. **Always-on hosting:** move the server and scheduler off the Mac to a small always-on host with a
   fixed URL, and replace the quick tunnel.
7. **Production WhatsApp:** permanent token, approved templates, business verification, real number.
8. **Leftover test data:** a fake student from Meta's sample webhook is in
   the local database. It's harmless (never finished onboarding) but can be deleted.

## Tools added on 25 Nov

- `scripts/force_digest.py N`: sends a 1-, 2- or 3-role digest of fictional roles to whoever last messaged
  the bot, skipping matching, review and the daily cap. `--cleanup` removes the demo roles and their
  digests. Always run the cleanup before running the scheduler for real students.
- `instern/ingest.py`: page sources are fingerprinted (`page_snapshots` table) and only re-read
  when their text changes.
