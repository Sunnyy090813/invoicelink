# InvoiceLink

**Tell Claude what you did. Get paid.**

Freelancers and small businesses describe their work to their own Claude
("Invoice Acme for 3 days of design at ₹8,000 a day, plus 18% GST").
Claude writes the invoice and sends it into InvoiceLink through MCP.
InvoiceLink keeps it live: the owner checks and edits it, the client gets one
link to view and pay by UPI, and the owner sees when the client opened it and
whether it's paid.

**Accounts and security (v2):** anyone can sign up and gets their own workspace
and a **private MCP link signed with a JWT** (resettable if it leaks). Owners can add
**read-only viewers** (RBAC), and every action is recorded in an **audit log**:
by the owner, by Claude through MCP, by team members, and when a client opens an invoice.

**v3 additions:** a **React** dashboard (filters, search, live stats, and a
"New invoice" form) backed by a **JSON REST API**; a client **"I've paid"** button
that the owner confirms or rejects; one-click **payment reminders** for unpaid
invoices; all recorded in the audit log. React is bundled with the app (no CDN, no
build step).

**No AI inside.** The app has no AI libraries, no AI API keys and makes no model
calls. The customer's own Claude plan does all the AI work. The app only pays
for hosting.

---

## What's in the code

| File | What it does |
|---|---|
| `app.py` | The whole backend: database table, the 5 MCP tools Claude can use, the web pages and login |
| `*.html` | The pages: landing, sign-up, login, invoices, edit, settings, team, audit log, and the public client page |
| `dashboard.js` | The React dashboard component (uses the bundled `react*.js` and `htm.umd.js`) |
| `Dockerfile` | Runs the app in a container as a non-root user |
| `requirements.txt` | Python packages |
| `render.yaml` | One-click deploy setup for Render (web app + Postgres database) |

**MCP tools Claude can use:** `create_invoice`, `list_invoices`, `get_invoice`,
`update_invoice`, `set_invoice_status`.

Every number is checked before it's saved (no negative prices, quantity
must be more than 0, tax between 0 and 100%), so a bad request from Claude
can't create a wrong invoice.

---

## Run it on your laptop (5 minutes)

```bash
pip install -r requirements.txt
uvicorn app:app --reload
```

Open http://localhost:8000 and log in with **demo / demo1234**, or sign up.

With Docker instead:

```bash
docker build -t invoicelink .
docker run -p 8000:8000 invoicelink
```

---

## Put it live on the internet (about 15 minutes, free)

1. **Create a GitHub repo** called `invoicelink` and upload all these files
   (`app.py`, `requirements.txt`, `render.yaml`, `README.md`, `.gitignore`, the `templates` folder).
2. Go to **render.com** and sign up with your GitHub account.
3. Click **New → Blueprint**, pick your `invoicelink` repo, and click **Apply**.
   Render reads `render.yaml` and creates the web app and a free Postgres database.
4. When it asks for the missing values, fill in:
   - `ADMIN_PASSWORD`: a password for the test login, e.g. `volopay2026`
   - `BUSINESS_EMAIL`: your email
   - `UPI_ID`: any UPI ID (yours, or `demo@upi` for the demo)
5. Wait for the deploy to finish (3–5 minutes). Your app is now at
   `https://invoicelink-xxxx.onrender.com`.
6. Open it, log in with `demo` and your password, and check it works.

**Your MCP link** is your app URL + `/mcp`, for example
`https://invoicelink-xxxx.onrender.com/mcp`.

> Note: Render's free plan sleeps after 15 minutes without visitors. The first
> visit after that takes about a minute to wake up. Open the app once before
> recording the demo. (The free Postgres database lasts 30 days, which is plenty
> for the assignment.)

---

## Connect it to Claude (2 minutes)

1. In Claude (claude.ai or the desktop app), open **Customize → Connectors**.
2. Click **Add custom connector**.
3. Name: `InvoiceLink`. URL: `https://invoicelink-xxxx.onrender.com/mcp`.
4. Click **Add**. No sign-in is needed for the demo.
5. Start a new chat and make sure InvoiceLink is turned on in the chat's tools menu.

Free Claude accounts can add one custom connector, so anyone can test it.

**Your own private link:** sign up on the app, and your dashboard shows a private
link like `https://invoicelink-3vey.onrender.com/u/<token>/mcp`. Use that instead
of `/mcp` so Claude works only inside your own account. The shared `/mcp` link
always uses the demo account.

### Try these in Claude

- "Create an invoice for Acme Pvt Ltd (accounts@acme.in) for 3 days of brand design at ₹8,000 a day and a logo pack for ₹5,000. Add 18% GST, due in 7 days."
- "Show me all my unpaid invoices."
- "Change INV-1001 to 4 days of design instead of 3."
- "Mark INV-1001 as paid."

Then open the app: the invoice is there, you can edit any line, and the client
link shows the updated version straight away.

---

## What to submit to Volopay

1. **Video link:** the 5-minute pitch (see `PITCH.md`).
2. **Live app link:** `https://invoicelink-xxxx.onrender.com`, with test login `demo` / your password.
3. **MCP link:** `https://invoicelink-xxxx.onrender.com/mcp`, with the 5 steps from "Connect it to Claude" above.
