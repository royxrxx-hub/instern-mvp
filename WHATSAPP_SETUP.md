# WhatsApp Cloud API setup for instern

State on 25 Nov 2026 (afternoon): the bot works end to end on a Meta test number.
It receives messages, onboards from a CV, and replies with normal messages and digests. The main Instern
WhatsApp account is restricted until the business is verified, so only the test number works,
and only to the 5 recipients you add by hand. Templates are not approved yet. See
[STATUS.md](STATUS.md) for what's running and what's left.

## 1. Fill in .env

```
WHATSAPP_TOKEN=            # temporary token for now; a System User token after step 4
WHATSAPP_PHONE_NUMBER_ID=<your phone number ID>
WHATSAPP_VERIFY_TOKEN=     # any random string you choose; you'll type the same one into Meta
WHATSAPP_APP_SECRET=       # App Dashboard → App settings → Basic → App secret
WHATSAPP_GRAPH_VERSION=v25.0
WHATSAPP_TEMPLATE_LANG=en_US
```

Check the token and number work (read-only, sends nothing):

```bash
uv run python -m instern.wa_cli check
```

Send yourself a test (the `text` one only arrives if you messaged the test number in the last 24 hours):

```bash
uv run python -m instern.wa_cli template 852XXXXXXXX jaspers_market_order_confirmation_v1 --lang en_US -p "John Doe" -p 123456 -p "Nov 25, 2026"
uv run python -m instern.wa_cli text 852XXXXXXXX "Hello from instern"
```

A failure prints Meta's error code with a hint: 190 means the token expired, 131047 means you're
outside the 24-hour window, 131030 means the number isn't on the test recipient list, and 132001
means the template name or language doesn't match.

## 2. Submit the templates

WhatsApp Manager → Message templates → Create template. Language: English (US), matching
`en_US`. Meta doesn't allow a body that starts or ends with a variable, so each one ends with
fixed text. Meta decides the category, and may move "Utility" job alerts to "Marketing".

**`instern_alert`** (one role; Utility) with quick-reply buttons **Save 1** and **More**:

```
New role for you:

*{{1}}*
{{2}}
⏳ {{3}}
🔗 {{4}}

Reply save 1, more, or pause
```

Example values for review: `Summer Analyst 2027` · `Citi · global bank` · `Closes in 5 days (Mon 30 Nov)` · `https://instern.app/j/abc123`

**`instern_digest_2`** (Marketing) with buttons **Save 1**, **Save 2** and **More**, and
**`instern_digest_3`** with **Save 1**, **Save 2** and **Save 3**: bodies are in the README.

**`instern_reminder`** (Utility) with buttons **Applied**, **Not yet** and **Skipping**:

```
⏰ *{{1}}* at {{2}} closes tomorrow.
🔗 {{3}}

Did you apply?
```

Until these are approved you can still test: message the test number first, and for the next
24 hours the bot replies with normal messages, which need no template.

## 3. Connect the webhook

1. Start the server and a tunnel in two terminal tabs:
   ```bash
   uv run uvicorn instern.app:app --port 8000
   cloudflared tunnel --url http://localhost:8000
   ```
2. App Dashboard → WhatsApp → Configuration → Webhook → Edit. Callback URL is the tunnel's
   `https://….trycloudflare.com/webhook`, and Verify token is your `WHATSAPP_VERIFY_TOKEN`.
   Meta calls `GET /webhook`, and the server answers the challenge.
3. Under Webhook fields, subscribe to **messages**. Incoming texts, button taps, CVs and delivery
   statuses all arrive on that field.
4. Set `INSTERN_LINK_BASE` to the tunnel address plus `/j`, then restart the server.
5. **Publish the app** (App Dashboard → Publish → Publish). While the app is unpublished, Meta
   only delivers the dashboard's **Test** webhooks. Real messages aren't delivered, not even from admins or testers.
   Done on 25 Nov 2026.
6. **Subscribe the app to the WhatsApp account.** The test account (`Test Messaging Account`,
   ID `<your WABA ID>`) started out subscribed only to Meta's own "WA DevX Webhook Events" app,
   so real messages went there instead of to instern. Check and fix with the Graph API:
   ```bash
   curl -s "https://graph.facebook.com/v25.0/<your WABA ID>/subscribed_apps?access_token=$WHATSAPP_TOKEN"
   curl -s -X POST "https://graph.facebook.com/v25.0/<your WABA ID>/subscribed_apps?access_token=$WHATSAPP_TOKEN"
   ```
   The list should include `instern`. Done on 25 Nov 2026. Repeat for the main Instern account later.
   Undo with `-X DELETE`.
7. Put your phone on the test number's recipient list (API Setup → Recipient → Manage phone
   number list). Without it the bot receives your message but its reply fails with `131030`.
8. Text "Hi instern" to the test number from your phone.

The server checks Meta's `X-Hub-Signature-256` signature using `WHATSAPP_APP_SECRET`. If messages
are rejected with 401, the app secret is wrong.

### If your message gets no reply

Read the server tab first:

| What the log shows | Cause | Fix |
| --- | --- | --- |
| Meta's `GET /webhook … 200` and nothing after | App unpublished, or app not subscribed to the WhatsApp account | Steps 5 and 6 |
| `POST /webhook … 200`, then `WhatsApp API error 131030` | Sender isn't on the recipient list (Meta's sample sender `+1 631 555 1181` never is) | Step 7 |
| `POST /webhook … 401` | Wrong `WHATSAPP_APP_SECRET` | Copy it again from App settings → Basic |
| `WhatsApp API error 190` | Token expired | New token, or step 4 below |
| Nothing at all | Mac asleep, or the tunnel restarted with a new address | Wake the Mac. For a new address, update the Callback URL and `INSTERN_LINK_BASE` |

Meta's addresses start with `2a03:2880`, so those log lines are Meta. Messages sent while the webhook was broken
are not resent, so text again after fixing.

## 4. Make a permanent token (System User)

The temporary token dies after about 24 hours. A System User token doesn't expire.

1. Business Settings (business.facebook.com/settings) → Users → **System users** → **Add**.
   Name it `instern-bot`, role **Admin**.
2. With the system user selected, choose **Assign assets**:
   - Apps → `instern` → Full control.
   - WhatsApp accounts → `Test Messaging Account` → Full control (later, also the main Instern account).
3. Click **Generate new token**. App: `instern`. Expiry: **Never**. Permissions:
   `whatsapp_business_messaging` and `whatsapp_business_management`.
4. Copy the token into `WHATSAPP_TOKEN` in `.env` straight away; Meta shows it once. Don't paste
   it into chats or commit it.
5. Run `uv run python -m instern.wa_cli check` to confirm it works.

## 5. Later: real number

Verify the business in Security Centre (needs a Hong Kong Business Registration certificate in
the name Instern, plus a matching website). Then add a real number to the main Instern account,
re-submit the templates there, and change `WHATSAPP_PHONE_NUMBER_ID`.
