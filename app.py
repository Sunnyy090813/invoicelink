"""
InvoiceLink: invoices that Claude writes, and this app keeps live.

How it works
- The customer connects their own Claude to this app through MCP.
- Claude does the thinking: it turns "I did 3 days of design work for Acme"
  into a proper invoice and calls the create_invoice tool.
- This app does everything else: stores the invoice, lets the owner edit it,
  gives the client a live link, and tracks whether it has been paid.

There is NO AI inside this app: no AI libraries, no AI API keys, no model calls.
"""

import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import (Column, DateTime, Float, Integer, MetaData, String,
                        Table, Text, create_engine, func, insert, select,
                        update)
from starlette.middleware.sessions import SessionMiddleware

# --------------------------------------------------------------------------
# Settings (all from environment variables, with safe defaults for local use)
# --------------------------------------------------------------------------
BASE_URL = (os.environ.get("BASE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "demo")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "demo1234")
SECRET_KEY = os.environ.get("SECRET_KEY", "change-me-in-production")
BUSINESS_NAME = os.environ.get("BUSINESS_NAME", "Umesh Studio")
BUSINESS_EMAIL = os.environ.get("BUSINESS_EMAIL", "hello@example.com")
UPI_ID = os.environ.get("UPI_ID", "yourname@upi")
DEFAULT_CURRENCY = os.environ.get("DEFAULT_CURRENCY", "INR")

db_url = os.environ.get("DATABASE_URL", "sqlite:///./invoicelink.db")
if db_url.startswith("postgres://"):  # Render/Heroku style URL
    db_url = db_url.replace("postgres://", "postgresql://", 1)
engine = create_engine(
    db_url,
    pool_pre_ping=True,
    connect_args={"check_same_thread": False} if db_url.startswith("sqlite") else {},
)

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
metadata = MetaData()
invoices = Table(
    "invoices",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("number", String(20), unique=True, nullable=False),
    Column("token", String(40), unique=True, nullable=False),  # public link id
    Column("client_name", String(200), nullable=False),
    Column("client_email", String(200), default=""),
    Column("currency", String(8), default="INR"),
    Column("items", Text, nullable=False),  # JSON list of line items
    Column("tax_percent", Float, default=0.0),
    Column("notes", Text, default=""),
    Column("due_date", String(10), default=""),  # YYYY-MM-DD
    Column("status", String(10), default="draft"),  # draft / sent / paid
    Column("views", Integer, default=0),  # how many times the client opened it
    Column("created_at", DateTime, default=lambda: datetime.now(timezone.utc)),
    Column("paid_at", DateTime, nullable=True),
)
metadata.create_all(engine)

STATUSES = ("draft", "sent", "paid")


def clean_items(items):
    """Validate line items. Every number must make sense before we save it."""
    if not isinstance(items, list) or not items:
        raise ValueError("An invoice needs at least one line item.")
    cleaned = []
    for i, it in enumerate(items, 1):
        desc = str(it.get("description", "")).strip()
        try:
            qty = float(it.get("quantity", 1))
            price = float(it.get("unit_price", 0))
        except (TypeError, ValueError):
            raise ValueError(f"Line {i}: quantity and unit_price must be numbers.")
        if not desc:
            raise ValueError(f"Line {i}: description is empty.")
        if qty <= 0:
            raise ValueError(f"Line {i}: quantity must be more than 0.")
        if price < 0:
            raise ValueError(f"Line {i}: unit_price cannot be negative.")
        cleaned.append({"description": desc[:300], "quantity": qty, "unit_price": round(price, 2)})
    return cleaned


def totals(items, tax_percent):
    subtotal = round(sum(i["quantity"] * i["unit_price"] for i in items), 2)
    tax = round(subtotal * (tax_percent or 0) / 100, 2)
    return subtotal, tax, round(subtotal + tax, 2)


def next_number(conn):
    last = conn.execute(select(func.max(invoices.c.id))).scalar() or 0
    return f"INV-{1001 + last}"


def row_to_dict(row):
    d = dict(row._mapping)
    d["items"] = json.loads(d["items"])
    d["subtotal"], d["tax"], d["total"] = totals(d["items"], d["tax_percent"])
    d["public_url"] = f"{BASE_URL}/i/{d['token']}"
    d["edit_url"] = f"{BASE_URL}/invoices/{d['id']}"
    d["overdue"] = (
        d["status"] != "paid" and bool(d["due_date"]) and d["due_date"] < date.today().isoformat()
    )
    return d


def summary(d):
    """Short, plain view of an invoice for Claude."""
    return {
        "number": d["number"],
        "client": d["client_name"],
        "total": f"{d['currency']} {d['total']:,.2f}",
        "status": d["status"] + (" (overdue)" if d["overdue"] else ""),
        "due_date": d["due_date"],
        "client_views": d["views"],
        "client_link": d["public_url"],
        "edit_link": d["edit_url"],
    }


def get_by_number(conn, number):
    row = conn.execute(select(invoices).where(invoices.c.number == number.strip().upper())).first()
    if not row:
        raise ValueError(f"No invoice called {number}. Use list_invoices to see them all.")
    return row


# --------------------------------------------------------------------------
# MCP server: the actions Claude can take
# --------------------------------------------------------------------------
mcp = FastMCP(
    "InvoiceLink",
    instructions=(
        "InvoiceLink creates and tracks invoices for freelancers and small businesses. "
        "When the user describes work they did, turn it into clear line items "
        "(description, quantity, unit_price) and call create_invoice. "
        "Always give the user the client_link and edit_link from the result."
    ),
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


@mcp.tool()
def create_invoice(
    client_name: str,
    items: list[dict],
    client_email: str = "",
    currency: str = "",
    tax_percent: float = 0.0,
    due_in_days: int = 14,
    notes: str = "",
) -> dict:
    """Create a new invoice and return a live link to share with the client.

    items: list of line items, each {"description": str, "quantity": number, "unit_price": number}.
    currency: e.g. INR, USD (defaults to the business currency).
    tax_percent: e.g. 18 for 18% GST.
    due_in_days: days until payment is due (default 14).
    """
    if not client_name.strip():
        raise ValueError("client_name is required.")
    if not (0 <= tax_percent <= 100):
        raise ValueError("tax_percent must be between 0 and 100.")
    cleaned = clean_items(items)
    due = (date.today() + timedelta(days=max(0, int(due_in_days)))).isoformat()
    with engine.begin() as conn:
        number = next_number(conn)
        res = conn.execute(
            insert(invoices).values(
                number=number,
                token=secrets.token_urlsafe(12),
                client_name=client_name.strip()[:200],
                client_email=client_email.strip()[:200],
                currency=(currency or DEFAULT_CURRENCY).upper()[:8],
                items=json.dumps(cleaned),
                tax_percent=float(tax_percent),
                notes=notes.strip()[:2000],
                due_date=due,
                status="draft",
            )
        )
        row = conn.execute(select(invoices).where(invoices.c.id == res.inserted_primary_key[0])).first()
    return {"created": True, **summary(row_to_dict(row))}


@mcp.tool()
def list_invoices(status: str = "all") -> dict:
    """List invoices. status: all, draft, sent, paid, or overdue."""
    with engine.connect() as conn:
        rows = [row_to_dict(r) for r in conn.execute(select(invoices).order_by(invoices.c.id.desc()))]
    if status == "overdue":
        rows = [r for r in rows if r["overdue"]]
    elif status in STATUSES:
        rows = [r for r in rows if r["status"] == status]
    unpaid = sum(r["total"] for r in rows if r["status"] != "paid")
    return {"count": len(rows), "unpaid_total": round(unpaid, 2), "invoices": [summary(r) for r in rows]}


@mcp.tool()
def get_invoice(number: str) -> dict:
    """Get full details of one invoice by its number, e.g. INV-1001."""
    with engine.connect() as conn:
        d = row_to_dict(get_by_number(conn, number))
    return {**summary(d), "items": d["items"], "subtotal": d["subtotal"], "tax": d["tax"], "notes": d["notes"]}


@mcp.tool()
def update_invoice(
    number: str,
    items: list[dict] | None = None,
    client_name: str | None = None,
    client_email: str | None = None,
    tax_percent: float | None = None,
    due_date: str | None = None,
    notes: str | None = None,
) -> dict:
    """Change an existing invoice. Only pass the fields to change.
    items replaces all line items. due_date format: YYYY-MM-DD."""
    changes = {}
    if items is not None:
        changes["items"] = json.dumps(clean_items(items))
    if client_name is not None:
        changes["client_name"] = client_name.strip()[:200]
    if client_email is not None:
        changes["client_email"] = client_email.strip()[:200]
    if tax_percent is not None:
        if not (0 <= tax_percent <= 100):
            raise ValueError("tax_percent must be between 0 and 100.")
        changes["tax_percent"] = float(tax_percent)
    if due_date is not None:
        date.fromisoformat(due_date)  # raises if not a real date
        changes["due_date"] = due_date
    if notes is not None:
        changes["notes"] = notes.strip()[:2000]
    if not changes:
        raise ValueError("Nothing to change.")
    with engine.begin() as conn:
        row = get_by_number(conn, number)
        conn.execute(update(invoices).where(invoices.c.id == row.id).values(**changes))
        row = conn.execute(select(invoices).where(invoices.c.id == row.id)).first()
    return {"updated": True, **summary(row_to_dict(row))}


@mcp.tool()
def set_invoice_status(number: str, status: str) -> dict:
    """Mark an invoice as draft, sent, or paid."""
    status = status.strip().lower()
    if status not in STATUSES:
        raise ValueError("status must be draft, sent, or paid.")
    with engine.begin() as conn:
        row = get_by_number(conn, number)
        conn.execute(
            update(invoices)
            .where(invoices.c.id == row.id)
            .values(status=status, paid_at=datetime.now(timezone.utc) if status == "paid" else None)
        )
        row = conn.execute(select(invoices).where(invoices.c.id == row.id)).first()
    return {"updated": True, **summary(row_to_dict(row))}


# --------------------------------------------------------------------------
# Web app: what people see in the browser
# --------------------------------------------------------------------------
mcp_app = mcp.streamable_http_app()  # serves POST /mcp


@asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="InvoiceLink", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, https_only=BASE_URL.startswith("https"))
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["qty"] = lambda q: f"{q:g}"
templates.env.globals.update(BUSINESS_NAME=BUSINESS_NAME, BUSINESS_EMAIL=BUSINESS_EMAIL, UPI_ID=UPI_ID)


def logged_in(request: Request) -> bool:
    return request.session.get("user") == ADMIN_USERNAME


def need_login(request: Request):
    if not logged_in(request):
        raise HTTPException(status_code=303, headers={"Location": "/login"})


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    if not logged_in(request):
        return templates.TemplateResponse(request, "landing.html", {"mcp_url": f"{BASE_URL}/mcp"})
    with engine.connect() as conn:
        rows = [row_to_dict(r) for r in conn.execute(select(invoices).order_by(invoices.c.id.desc()))]
    stats = {
        "unpaid": round(sum(r["total"] for r in rows if r["status"] != "paid"), 2),
        "paid": round(sum(r["total"] for r in rows if r["status"] == "paid"), 2),
        "overdue": sum(1 for r in rows if r["overdue"]),
        "count": len(rows),
    }
    return templates.TemplateResponse(
        request, "dashboard.html", {"rows": rows, "stats": stats, "mcp_url": f"{BASE_URL}/mcp"}
    )


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": ""})


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    if secrets.compare_digest(username, ADMIN_USERNAME) and secrets.compare_digest(password, ADMIN_PASSWORD):
        request.session["user"] = ADMIN_USERNAME
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"error": "Wrong username or password."}, status_code=401)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@app.get("/invoices/{inv_id}", response_class=HTMLResponse)
def edit_page(request: Request, inv_id: int):
    need_login(request)
    with engine.connect() as conn:
        row = conn.execute(select(invoices).where(invoices.c.id == inv_id)).first()
    if not row:
        raise HTTPException(404, "Invoice not found")
    return templates.TemplateResponse(request, "edit.html", {"inv": row_to_dict(row), "error": "", "saved": request.query_params.get("saved")})


@app.post("/invoices/{inv_id}")
async def save_invoice(request: Request, inv_id: int):
    need_login(request)
    form = await request.form()
    descs = form.getlist("description")
    qtys = form.getlist("quantity")
    prices = form.getlist("unit_price")
    raw_items = [
        {"description": d, "quantity": q, "unit_price": p}
        for d, q, p in zip(descs, qtys, prices)
        if str(d).strip()
    ]
    with engine.connect() as conn:
        row = conn.execute(select(invoices).where(invoices.c.id == inv_id)).first()
    if not row:
        raise HTTPException(404, "Invoice not found")
    try:
        items = clean_items(raw_items)
        tax = float(form.get("tax_percent") or 0)
        if not (0 <= tax <= 100):
            raise ValueError("Tax must be between 0 and 100.")
        due = str(form.get("due_date") or "")
        if due:
            date.fromisoformat(due)
        status = str(form.get("status") or "draft")
        if status not in STATUSES:
            raise ValueError("Unknown status.")
        client_name = str(form.get("client_name") or "").strip()
        if not client_name:
            raise ValueError("Client name is required.")
    except ValueError as e:
        inv = row_to_dict(row)
        return templates.TemplateResponse(request, "edit.html", {"inv": inv, "error": str(e), "saved": None}, status_code=400)
    with engine.begin() as conn:
        conn.execute(
            update(invoices)
            .where(invoices.c.id == inv_id)
            .values(
                client_name=client_name[:200],
                client_email=str(form.get("client_email") or "").strip()[:200],
                currency=str(form.get("currency") or DEFAULT_CURRENCY).upper()[:8],
                items=json.dumps(items),
                tax_percent=tax,
                due_date=due,
                notes=str(form.get("notes") or "").strip()[:2000],
                status=status,
                paid_at=(row.paid_at or datetime.now(timezone.utc)) if status == "paid" else None,
            )
        )
    return RedirectResponse(f"/invoices/{inv_id}?saved=1", status_code=303)


@app.post("/invoices/{inv_id}/delete")
def delete_invoice(request: Request, inv_id: int):
    need_login(request)
    with engine.begin() as conn:
        conn.execute(invoices.delete().where(invoices.c.id == inv_id))
    return RedirectResponse("/", status_code=303)


@app.get("/i/{token}", response_class=HTMLResponse)
def public_invoice(request: Request, token: str):
    """The live page the client opens. No login needed."""
    with engine.begin() as conn:
        row = conn.execute(select(invoices).where(invoices.c.token == token)).first()
        if not row:
            raise HTTPException(404, "Invoice not found")
        if not logged_in(request):  # count only real client views
            conn.execute(update(invoices).where(invoices.c.id == row.id).values(views=invoices.c.views + 1))
            if row.status == "draft":
                conn.execute(update(invoices).where(invoices.c.id == row.id).values(status="sent"))
        row = conn.execute(select(invoices).where(invoices.c.id == row.id)).first()
    inv = row_to_dict(row)
    upi_link = f"upi://pay?pa={UPI_ID}&pn={BUSINESS_NAME}&am={inv['total']:.2f}&cu={inv['currency']}&tn={inv['number']}"
    return templates.TemplateResponse(request, "public.html", {"inv": inv, "upi_link": upi_link, "owner": logged_in(request)})


@app.get("/health")
def health():
    return {"ok": True}


# MCP lives at /mcp. Mounted last so the web routes above take priority.
app.mount("/", mcp_app)
