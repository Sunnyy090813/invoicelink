"""
InvoiceLink: invoices that Claude writes, and this app keeps live.

How it works
- Each user signs up and gets a private MCP link (secured with a signed JWT).
- They connect their own Claude to that link. Claude does the thinking: it turns
  "I did 3 days of design work for Acme" into a proper invoice.
- This app does everything else: stores invoices per user, lets the owner edit
  them, gives the client a live link, tracks views and payment, and keeps an
  audit log of every change.

Roles (RBAC)
- owner:  full access to their workspace (invoices, settings, team, API link)
- viewer: read-only access to an owner's invoices (e.g. an accountant)

There is NO AI inside this app: no AI libraries, no AI API keys, no model calls.
"""

import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import jwt
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import (Column, DateTime, Float, Integer, MetaData, String,
                        Table, Text, create_engine, func, inspect, insert,
                        select, text, update)
from starlette.middleware.sessions import SessionMiddleware

# --------------------------------------------------------------------------
# Settings (environment variables, with safe defaults for local use)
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

users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(200), unique=True, nullable=False),  # email (or "demo")
    Column("name", String(200), default=""),
    Column("password_hash", String(300), nullable=False),
    Column("role", String(10), default="owner"),  # owner / viewer
    Column("owner_id", Integer, nullable=True),  # for viewers: whose invoices they can see
    Column("business_name", String(200), default=""),
    Column("business_email", String(200), default=""),
    Column("upi_id", String(100), default=""),
    Column("currency", String(8), default="INR"),
    Column("token_version", Integer, default=1),  # bump to revoke the private MCP link
    Column("created_at", DateTime, default=lambda: datetime.now(timezone.utc)),
)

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
    Column("views", Integer, default=0),
    Column("created_at", DateTime, default=lambda: datetime.now(timezone.utc)),
    Column("paid_at", DateTime, nullable=True),
    Column("owner_id", Integer, nullable=True),  # which owner's workspace
    Column("client_paid_at", DateTime, nullable=True),  # client clicked "I've paid"
)

audit_log = Table(
    "audit_log",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("owner_id", Integer, nullable=False),
    Column("actor", String(200), nullable=False),  # user email, "Claude (MCP)", or "Client"
    Column("action", String(60), nullable=False),
    Column("target", String(60), default=""),
    Column("details", Text, default=""),
    Column("created_at", DateTime, default=lambda: datetime.now(timezone.utc)),
)

metadata.create_all(engine)

# Upgrade a v1 database (invoices without owner_id) in place.
_cols = {c["name"] for c in inspect(engine).get_columns("invoices")}
with engine.begin() as conn:
    if "owner_id" not in _cols:
        conn.execute(text("ALTER TABLE invoices ADD COLUMN owner_id INTEGER"))
    if "client_paid_at" not in _cols:
        conn.execute(text("ALTER TABLE invoices ADD COLUMN client_paid_at TIMESTAMP"))

STATUSES = ("draft", "sent", "paid")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --------------------------------------------------------------------------
# Passwords (PBKDF2-SHA256 with a random salt) and audit logging
# --------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    return f"pbkdf2${salt}${digest}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        return False
    test = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    return hmac.compare_digest(test, digest)  # constant-time comparison


def log(conn, owner_id, actor, action, target="", details=""):
    conn.execute(
        insert(audit_log).values(
            owner_id=owner_id, actor=actor[:200], action=action, target=target, details=str(details)[:1000]
        )
    )


# Create (or refresh) the demo account and hand any old invoices to it.
with engine.begin() as conn:
    demo = conn.execute(select(users).where(users.c.username == ADMIN_USERNAME)).first()
    if demo is None:
        res = conn.execute(
            insert(users).values(
                username=ADMIN_USERNAME, name="Demo", password_hash=hash_password(ADMIN_PASSWORD), role="owner",
                business_name=BUSINESS_NAME, business_email=BUSINESS_EMAIL, upi_id=UPI_ID,
                currency=DEFAULT_CURRENCY, token_version=1,
            )
        )
        DEMO_ID = res.inserted_primary_key[0]
    else:
        DEMO_ID = demo.id
        if not check_password(ADMIN_PASSWORD, demo.password_hash):
            conn.execute(update(users).where(users.c.id == DEMO_ID).values(password_hash=hash_password(ADMIN_PASSWORD)))
    conn.execute(update(invoices).where(invoices.c.owner_id.is_(None)).values(owner_id=DEMO_ID))


# --------------------------------------------------------------------------
# Private MCP links: a signed JWT in the URL identifies the user
# --------------------------------------------------------------------------
def make_mcp_token(user_row) -> str:
    return jwt.encode({"uid": user_row.id, "v": user_row.token_version or 1, "typ": "mcp"}, SECRET_KEY, algorithm="HS256")


def verify_mcp_token(token: str):
    try:
        data = jwt.decode(token, SECRET_KEY, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if data.get("typ") != "mcp":
        return None
    with engine.connect() as conn:
        u = conn.execute(select(users).where(users.c.id == data.get("uid"))).first()
    if not u or u.role != "owner" or (u.token_version or 1) != data.get("v"):
        return None  # unknown user, not an owner, or link was regenerated
    return u.id


def mcp_url_for(user_row) -> str:
    return f"{BASE_URL}/u/{make_mcp_token(user_row)}/mcp"


current_owner = contextvars.ContextVar("current_owner", default=None)


def mcp_owner() -> int:
    owner_id = current_owner.get()
    if owner_id is None:
        raise ValueError("Not authorised. Use your private MCP link from InvoiceLink settings.")
    return owner_id


# --------------------------------------------------------------------------
# Invoice helpers
# --------------------------------------------------------------------------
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
    d["overdue"] = d["status"] != "paid" and bool(d["due_date"]) and d["due_date"] < date.today().isoformat()
    d["client_says_paid"] = d["status"] != "paid" and d.get("client_paid_at") is not None
    return d


def summary(d):
    return {
        "number": d["number"],
        "client": d["client_name"],
        "total": f"{d['currency']} {d['total']:,.2f}",
        "status": d["status"] + (" (overdue)" if d["overdue"] else ""),
        "due_date": d["due_date"],
        "client_views": d["views"],
        "payment": (
            "paid (confirmed by owner" + (", client also marked it as paid)" if d.get("client_paid_at") else ")")
            if d["status"] == "paid"
            else ("client says they have paid; waiting for the owner to confirm" if d["client_says_paid"] else "not paid yet")
        ),
        "client_link": d["public_url"],
        "edit_link": d["edit_url"],
    }


def get_by_number(conn, owner_id, number):
    row = conn.execute(
        select(invoices).where(invoices.c.number == number.strip().upper(), invoices.c.owner_id == owner_id)
    ).first()
    if not row:
        raise ValueError(f"No invoice called {number}. Use list_invoices to see them all.")
    return row


def owner_row(conn, owner_id):
    return conn.execute(select(users).where(users.c.id == owner_id)).first()


# --------------------------------------------------------------------------
# MCP server: the actions Claude can take (always inside one user's workspace)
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
CLAUDE = "Claude (MCP)"


def create_invoice_record(owner_id, actor, client_name, items, client_email="", currency="",
                          tax_percent=0.0, due_in_days=14, notes=""):
    """Validate and save a new invoice. Used by both Claude (MCP) and the web app."""
    if not str(client_name or "").strip():
        raise ValueError("Client name is required.")
    try:
        tax_percent = float(tax_percent or 0)
        due_in_days = int(due_in_days if due_in_days not in (None, "") else 14)
    except (TypeError, ValueError):
        raise ValueError("Tax and due days must be numbers.")
    if not (0 <= tax_percent <= 100):
        raise ValueError("tax_percent must be between 0 and 100.")
    if not (0 <= due_in_days <= 365):
        raise ValueError("Due days must be between 0 and 365.")
    client_email = str(client_email or "").strip()
    if client_email and not EMAIL_RE.match(client_email):
        raise ValueError("Client email doesn't look valid.")
    cleaned = clean_items(items)
    due = (date.today() + timedelta(days=due_in_days)).isoformat()
    with engine.begin() as conn:
        default_cur = owner_row(conn, owner_id).currency or DEFAULT_CURRENCY
        number = next_number(conn)
        res = conn.execute(
            insert(invoices).values(
                number=number, token=secrets.token_urlsafe(12), client_name=str(client_name).strip()[:200],
                client_email=client_email[:200], currency=(currency or default_cur).upper()[:8],
                items=json.dumps(cleaned), tax_percent=tax_percent, notes=str(notes or "").strip()[:2000],
                due_date=due, status="draft", owner_id=owner_id,
            )
        )
        row = conn.execute(select(invoices).where(invoices.c.id == res.inserted_primary_key[0])).first()
        d = row_to_dict(row)
        log(conn, owner_id, actor, "invoice.created", number, f"{d['client_name']}, total {d['currency']} {d['total']:,.2f}")
    return d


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
    owner_id = mcp_owner()
    d = create_invoice_record(owner_id, CLAUDE, client_name, items, client_email, currency, tax_percent, due_in_days, notes)
    return {"created": True, **summary(d)}


@mcp.tool()
def list_invoices(status: str = "all") -> dict:
    """List invoices. status: all, draft, sent, paid, or overdue."""
    owner_id = mcp_owner()
    with engine.connect() as conn:
        rows = [
            row_to_dict(r)
            for r in conn.execute(select(invoices).where(invoices.c.owner_id == owner_id).order_by(invoices.c.id.desc()))
        ]
    if status == "overdue":
        rows = [r for r in rows if r["overdue"]]
    elif status in STATUSES:
        rows = [r for r in rows if r["status"] == status]
    unpaid = sum(r["total"] for r in rows if r["status"] != "paid")
    return {"count": len(rows), "unpaid_total": round(unpaid, 2), "invoices": [summary(r) for r in rows]}


@mcp.tool()
def get_invoice(number: str) -> dict:
    """Get full details of one invoice by its number, e.g. INV-1001."""
    owner_id = mcp_owner()
    with engine.connect() as conn:
        d = row_to_dict(get_by_number(conn, owner_id, number))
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
    owner_id = mcp_owner()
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
        date.fromisoformat(due_date)
        changes["due_date"] = due_date
    if notes is not None:
        changes["notes"] = notes.strip()[:2000]
    if not changes:
        raise ValueError("Nothing to change.")
    with engine.begin() as conn:
        row = get_by_number(conn, owner_id, number)
        conn.execute(update(invoices).where(invoices.c.id == row.id).values(**changes))
        row = conn.execute(select(invoices).where(invoices.c.id == row.id)).first()
        d = row_to_dict(row)
        log(conn, owner_id, CLAUDE, "invoice.updated", d["number"], "changed: " + ", ".join(sorted(changes)))
    return {"updated": True, **summary(d)}


@mcp.tool()
def set_invoice_status(number: str, status: str) -> dict:
    """Mark an invoice as draft, sent, or paid."""
    owner_id = mcp_owner()
    status = status.strip().lower()
    if status not in STATUSES:
        raise ValueError("status must be draft, sent, or paid.")
    with engine.begin() as conn:
        row = get_by_number(conn, owner_id, number)
        conn.execute(
            update(invoices).where(invoices.c.id == row.id)
            .values(status=status, paid_at=datetime.now(timezone.utc) if status == "paid" else None,
                    client_paid_at=row.client_paid_at if status == "paid" else None)
        )
        row = conn.execute(select(invoices).where(invoices.c.id == row.id)).first()
        log(conn, owner_id, CLAUDE, "invoice.status", row.number, f"{row.status}")
    return {"updated": True, **summary(row_to_dict(row))}


# --------------------------------------------------------------------------
# Web app
# --------------------------------------------------------------------------
mcp_app = mcp.streamable_http_app()  # serves POST /mcp


@asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():
        yield


web = FastAPI(title="InvoiceLink", lifespan=lifespan, docs_url=None, redoc_url=None)
web.add_middleware(SessionMiddleware, secret_key=SECRET_KEY, https_only=BASE_URL.startswith("https"), same_site="lax")
_here = Path(__file__).parent
templates = Jinja2Templates(directory=str(_here / "templates" if (_here / "templates").is_dir() else _here))
templates.env.filters["qty"] = lambda q: f"{q:g}"


def current_user(request: Request):
    uid = request.session.get("uid")
    if not uid:
        return None
    with engine.connect() as conn:
        return conn.execute(select(users).where(users.c.id == uid)).first()


def need_user(request: Request, owner_only: bool = False):
    u = current_user(request)
    if not u:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    if owner_only and u.role != "owner":
        raise HTTPException(status_code=403, detail="Only the account owner can do this.")
    return u


def workspace(u) -> int:
    return u.owner_id if u.role == "viewer" else u.id


def render(request, name, ctx=None, status_code=200):
    ctx = dict(ctx or {})
    ctx.setdefault("user", current_user(request))
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def load_invoice(conn, u, inv_id):
    row = conn.execute(select(invoices).where(invoices.c.id == inv_id, invoices.c.owner_id == workspace(u))).first()
    if not row:
        raise HTTPException(404, "Invoice not found")
    return row


@web.get("/", response_class=HTMLResponse)
def home(request: Request):
    u = current_user(request)
    if not u:
        return render(request, "landing.html")
    with engine.connect() as conn:
        rows = [
            row_to_dict(r)
            for r in conn.execute(select(invoices).where(invoices.c.owner_id == workspace(u)).order_by(invoices.c.id.desc()))
        ]
        owner = owner_row(conn, workspace(u))
    stats = {
        "unpaid": round(sum(r["total"] for r in rows if r["status"] != "paid"), 2),
        "paid": round(sum(r["total"] for r in rows if r["status"] == "paid"), 2),
        "overdue": sum(1 for r in rows if r["overdue"]),
        "count": len(rows),
    }
    return render(
        request, "dashboard.html",
        {"rows": rows, "stats": stats, "owner": owner, "mcp_url": mcp_url_for(u) if u.role == "owner" else ""},
    )


@web.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html", {"error": ""})


@web.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    with engine.begin() as conn:
        u = conn.execute(select(users).where(users.c.username == username.strip().lower())).first() or \
            conn.execute(select(users).where(users.c.username == username.strip())).first()
        if u and check_password(password, u.password_hash):
            request.session.clear()
            request.session["uid"] = u.id
            log(conn, workspace(u), u.username, "user.login", "", f"role: {u.role}")
            return RedirectResponse("/", status_code=303)
    return render(request, "login.html", {"error": "Wrong email or password."}, status_code=401)


@web.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request):
    return render(request, "signup.html", {"error": "", "form": {}})


@web.post("/signup")
def signup(
    request: Request,
    name: str = Form(...),
    business_name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
):
    email = email.strip().lower()
    form = {"name": name, "business_name": business_name, "email": email}
    if not EMAIL_RE.match(email):
        return render(request, "signup.html", {"error": "Please enter a valid email.", "form": form}, 400)
    if len(password) < 8:
        return render(request, "signup.html", {"error": "Password must be at least 8 characters.", "form": form}, 400)
    with engine.begin() as conn:
        if conn.execute(select(users.c.id).where(users.c.username == email)).first():
            return render(request, "signup.html", {"error": "An account with this email already exists.", "form": form}, 400)
        res = conn.execute(
            insert(users).values(
                username=email, name=name.strip()[:200], password_hash=hash_password(password), role="owner",
                business_name=business_name.strip()[:200] or name.strip()[:200], business_email=email,
                upi_id="", currency=DEFAULT_CURRENCY, token_version=1,
            )
        )
        uid = res.inserted_primary_key[0]
        log(conn, uid, email, "user.signup")
    request.session.clear()
    request.session["uid"] = uid
    return RedirectResponse("/?welcome=1", status_code=303)


@web.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@web.get("/invoices/{inv_id}", response_class=HTMLResponse)
def edit_page(request: Request, inv_id: int):
    u = need_user(request)
    with engine.connect() as conn:
        row = load_invoice(conn, u, inv_id)
    return render(request, "edit.html", {"inv": row_to_dict(row), "error": "", "saved": request.query_params.get("saved")})


@web.post("/invoices/{inv_id}")
async def save_invoice(request: Request, inv_id: int):
    u = need_user(request, owner_only=True)
    form = await request.form()
    raw_items = [
        {"description": d, "quantity": q, "unit_price": p}
        for d, q, p in zip(form.getlist("description"), form.getlist("quantity"), form.getlist("unit_price"))
        if str(d).strip()
    ]
    with engine.connect() as conn:
        row = load_invoice(conn, u, inv_id)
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
        return render(request, "edit.html", {"inv": row_to_dict(row), "error": str(e), "saved": None}, 400)
    with engine.begin() as conn:
        conn.execute(
            update(invoices).where(invoices.c.id == inv_id).values(
                client_name=client_name[:200], client_email=str(form.get("client_email") or "").strip()[:200],
                currency=str(form.get("currency") or DEFAULT_CURRENCY).upper()[:8], items=json.dumps(items),
                tax_percent=tax, due_date=due, notes=str(form.get("notes") or "").strip()[:2000], status=status,
                paid_at=(row.paid_at or datetime.now(timezone.utc)) if status == "paid" else None,
                client_paid_at=row.client_paid_at if status == "paid" else None,
            )
        )
        _, _, total = totals(items, tax)
        log(conn, u.id, u.username, "invoice.updated", row.number, f"status {status}, total {total:,.2f}")
    return RedirectResponse(f"/invoices/{inv_id}?saved=1", status_code=303)


@web.post("/invoices/{inv_id}/delete")
def delete_invoice(request: Request, inv_id: int):
    u = need_user(request, owner_only=True)
    with engine.begin() as conn:
        row = load_invoice(conn, u, inv_id)
        conn.execute(invoices.delete().where(invoices.c.id == inv_id))
        log(conn, u.id, u.username, "invoice.deleted", row.number, row.client_name)
    return RedirectResponse("/", status_code=303)


@web.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    u = need_user(request, owner_only=True)
    return render(request, "settings.html", {"mcp_url": mcp_url_for(u), "saved": request.query_params.get("saved"), "error": ""})


@web.post("/settings")
def save_settings(
    request: Request,
    business_name: str = Form(""),
    business_email: str = Form(""),
    upi_id: str = Form(""),
    currency: str = Form("INR"),
):
    u = need_user(request, owner_only=True)
    with engine.begin() as conn:
        conn.execute(
            update(users).where(users.c.id == u.id).values(
                business_name=business_name.strip()[:200], business_email=business_email.strip()[:200],
                upi_id=upi_id.strip()[:100], currency=(currency.strip() or "INR").upper()[:8],
            )
        )
        log(conn, u.id, u.username, "settings.updated")
    return RedirectResponse("/settings?saved=1", status_code=303)


@web.post("/settings/regenerate-link")
def regenerate_link(request: Request):
    u = need_user(request, owner_only=True)
    with engine.begin() as conn:
        conn.execute(update(users).where(users.c.id == u.id).values(token_version=(u.token_version or 1) + 1))
        log(conn, u.id, u.username, "mcp_link.regenerated", "", "old link revoked")
    return RedirectResponse("/settings?saved=link", status_code=303)


@web.get("/team", response_class=HTMLResponse)
def team_page(request: Request):
    u = need_user(request, owner_only=True)
    with engine.connect() as conn:
        members = conn.execute(select(users).where(users.c.owner_id == u.id).order_by(users.c.id)).fetchall()
    return render(request, "team.html", {"members": members, "error": "", "added": request.query_params.get("added")})


@web.post("/team")
def add_viewer(request: Request, name: str = Form(...), email: str = Form(...), password: str = Form(...)):
    u = need_user(request, owner_only=True)
    email = email.strip().lower()
    err = ""
    if not EMAIL_RE.match(email):
        err = "Please enter a valid email."
    elif len(password) < 8:
        err = "Temporary password must be at least 8 characters."
    with engine.begin() as conn:
        if not err and conn.execute(select(users.c.id).where(users.c.username == email)).first():
            err = "An account with this email already exists."
        if err:
            members = conn.execute(select(users).where(users.c.owner_id == u.id)).fetchall()
            return render(request, "team.html", {"members": members, "error": err, "added": None}, 400)
        conn.execute(
            insert(users).values(
                username=email, name=name.strip()[:200], password_hash=hash_password(password),
                role="viewer", owner_id=u.id, token_version=1,
            )
        )
        log(conn, u.id, u.username, "team.viewer_added", "", email)
    return RedirectResponse("/team?added=1", status_code=303)


@web.post("/team/{member_id}/remove")
def remove_viewer(request: Request, member_id: int):
    u = need_user(request, owner_only=True)
    with engine.begin() as conn:
        m = conn.execute(select(users).where(users.c.id == member_id, users.c.owner_id == u.id)).first()
        if not m:
            raise HTTPException(404, "Team member not found")
        conn.execute(users.delete().where(users.c.id == member_id))
        log(conn, u.id, u.username, "team.viewer_removed", "", m.username)
    return RedirectResponse("/team", status_code=303)


@web.get("/audit", response_class=HTMLResponse)
def audit_page(request: Request):
    u = need_user(request, owner_only=True)
    with engine.connect() as conn:
        entries = conn.execute(
            select(audit_log).where(audit_log.c.owner_id == u.id).order_by(audit_log.c.id.desc()).limit(200)
        ).fetchall()
    return render(request, "audit.html", {"entries": entries})


@web.get("/i/{token}", response_class=HTMLResponse)
def public_invoice(request: Request, token: str):
    """The live page the client opens. No login needed."""
    u = current_user(request)
    with engine.begin() as conn:
        row = conn.execute(select(invoices).where(invoices.c.token == token)).first()
        if not row:
            raise HTTPException(404, "Invoice not found")
        is_team = bool(u) and workspace(u) == row.owner_id
        if not is_team:  # count only real client views
            conn.execute(update(invoices).where(invoices.c.id == row.id).values(views=invoices.c.views + 1))
            if row.status == "draft":
                conn.execute(update(invoices).where(invoices.c.id == row.id).values(status="sent"))
            log(conn, row.owner_id, "Client", "invoice.viewed", row.number)
        row = conn.execute(select(invoices).where(invoices.c.id == row.id)).first()
        owner = owner_row(conn, row.owner_id)
    inv = row_to_dict(row)
    biz = {
        "name": owner.business_name or owner.name or "InvoiceLink user",
        "email": owner.business_email or "",
        "upi": owner.upi_id or "",
    }
    upi_link = f"upi://pay?pa={biz['upi']}&pn={biz['name']}&am={inv['total']:.2f}&cu={inv['currency']}&tn={inv['number']}"
    return render(request, "public.html", {"inv": inv, "upi_link": upi_link, "owner": is_team, "biz": biz})


# --------------------------------------------------------------------------
# JSON API (used by the React dashboard). Session-authenticated, RBAC enforced.
# --------------------------------------------------------------------------
def api_user(request: Request, owner_only: bool = False):
    u = current_user(request)
    if not u:
        raise HTTPException(401, "Please log in.")
    if owner_only and u.role != "owner":
        raise HTTPException(403, "Read-only access: only the owner can do this.")
    return u


def api_invoice(d):
    return {
        "id": d["id"], "number": d["number"], "client_name": d["client_name"], "client_email": d["client_email"],
        "currency": d["currency"], "total": d["total"], "status": d["status"], "overdue": d["overdue"],
        "due_date": d["due_date"], "views": d["views"], "client_says_paid": d["client_says_paid"],
        "public_url": d["public_url"], "token": d["token"],
    }


@web.get("/api/me")
def api_me(request: Request):
    u = api_user(request)
    with engine.connect() as conn:
        owner = owner_row(conn, workspace(u))
    return {
        "email": u.username, "name": u.name, "role": u.role,
        "business_name": owner.business_name or owner.name, "currency": owner.currency or DEFAULT_CURRENCY,
        "mcp_url": mcp_url_for(u) if u.role == "owner" else None,
    }


@web.get("/api/invoices")
def api_list(request: Request):
    u = api_user(request)
    with engine.connect() as conn:
        rows = [
            row_to_dict(r)
            for r in conn.execute(select(invoices).where(invoices.c.owner_id == workspace(u)).order_by(invoices.c.id.desc()))
        ]
    return {
        "invoices": [api_invoice(r) for r in rows],
        "stats": {
            "unpaid": round(sum(r["total"] for r in rows if r["status"] != "paid"), 2),
            "paid": round(sum(r["total"] for r in rows if r["status"] == "paid"), 2),
            "overdue": sum(1 for r in rows if r["overdue"]),
            "to_confirm": sum(1 for r in rows if r["client_says_paid"]),
            "count": len(rows),
        },
    }


@web.post("/api/invoices")
async def api_create(request: Request):
    u = api_user(request, owner_only=True)
    try:
        body = await request.json()
        d = create_invoice_record(
            u.id, u.username, body.get("client_name"), body.get("items"), body.get("client_email", ""),
            body.get("currency", ""), body.get("tax_percent", 0), body.get("due_in_days", 14), body.get("notes", ""),
        )
    except (ValueError, AttributeError, TypeError) as e:
        return JSONResponse({"error": str(e) or "Invalid request."}, status_code=400)
    return JSONResponse(api_invoice(d), status_code=201)


@web.post("/api/invoices/{inv_id}/status")
async def api_status(request: Request, inv_id: int):
    u = api_user(request, owner_only=True)
    body = await request.json()
    status = str(body.get("status", "")).lower()
    if status not in STATUSES:
        return JSONResponse({"error": "status must be draft, sent, or paid."}, status_code=400)
    with engine.begin() as conn:
        row = load_invoice(conn, u, inv_id)
        confirmed = status == "paid" and row.client_paid_at is not None
        conn.execute(
            update(invoices).where(invoices.c.id == inv_id).values(
                status=status, paid_at=(row.paid_at or datetime.now(timezone.utc)) if status == "paid" else None,
                client_paid_at=row.client_paid_at if status == "paid" else None,
            )
        )
        action = "payment.confirmed" if confirmed else ("payment.rejected" if row.client_paid_at and status != "paid" else "invoice.status")
        log(conn, u.id, u.username, action, row.number, status)
        row = conn.execute(select(invoices).where(invoices.c.id == inv_id)).first()
    return api_invoice(row_to_dict(row))


@web.post("/api/invoices/{inv_id}/reminded")
def api_reminded(request: Request, inv_id: int):
    """The owner opened a reminder email for this invoice; record it in the audit log."""
    u = api_user(request, owner_only=True)
    with engine.begin() as conn:
        row = load_invoice(conn, u, inv_id)
        log(conn, u.id, u.username, "invoice.reminder_sent", row.number, row.client_email)
    return {"ok": True}


@web.post("/i/{token}/paid")
def client_marked_paid(token: str):
    """The client says they've paid. The owner still has to confirm it."""
    with engine.begin() as conn:
        row = conn.execute(select(invoices).where(invoices.c.token == token)).first()
        if not row:
            raise HTTPException(404, "Invoice not found")
        if row.status != "paid" and row.client_paid_at is None:
            conn.execute(update(invoices).where(invoices.c.id == row.id).values(client_paid_at=datetime.now(timezone.utc)))
            log(conn, row.owner_id, "Client", "payment.claimed", row.number, "client marked as paid")
    return RedirectResponse(f"/i/{token}?claimed=1", status_code=303)


STATIC_FILES = {"react.production.min.js", "react-dom.production.min.js", "htm.umd.js", "dashboard.js"}


@web.get("/static/{name}")
def static_file(name: str):
    """Serve the bundled React files and the dashboard component (whitelisted names only)."""
    if name not in STATIC_FILES:
        raise HTTPException(404, "Not found")
    return FileResponse(_here / name, media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=3600"})


@web.get("/health")
def health():
    return {"ok": True}


# MCP lives at /mcp. Mounted last so the web routes above take priority.
web.mount("/", mcp_app)


# --------------------------------------------------------------------------
# Front door: routes MCP requests to the right user's workspace
#   /u/<jwt>/mcp  -> that user's private link
#   /mcp          -> the shared demo workspace (kept for the public demo)
# --------------------------------------------------------------------------
_USER_MCP = re.compile(r"^/u/([A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)/mcp/?$")


class Router:
    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            m = _USER_MCP.match(path)
            if m:
                owner_id = verify_mcp_token(m.group(1))
                if owner_id is None:
                    resp = JSONResponse({"error": "Invalid or revoked MCP link. Get a new one in InvoiceLink settings."}, 401)
                    return await resp(scope, receive, send)
                scope = dict(scope, path="/mcp", raw_path=b"/mcp")
                tok = current_owner.set(owner_id)
                try:
                    return await self.inner(scope, receive, send)
                finally:
                    current_owner.reset(tok)
            if path in ("/mcp", "/mcp/"):
                tok = current_owner.set(DEMO_ID)
                try:
                    return await self.inner(scope, receive, send)
                finally:
                    current_owner.reset(tok)
        return await self.inner(scope, receive, send)


app = Router(web)
