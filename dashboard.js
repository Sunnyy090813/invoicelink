/* InvoiceLink dashboard, written in React (no build step).
 * Uses React 18 + htm (JSX-like templates in plain JavaScript).
 * Data comes from the app's JSON API: /api/me and /api/invoices.
 */
{
  const { useState, useEffect, useMemo, useCallback } = React;
  const html = htm.bind(React.createElement);

  const money = (n) => Number(n || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  async function api(path, options = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.error || body.detail || `Request failed (${res.status})`);
    return body;
  }

  function StatusPill({ inv }) {
    if (inv.status === "paid") return html`<span className="pill paid">paid</span>`;
    if (inv.client_says_paid) return html`<span className="pill warn">client says paid</span>`;
    if (inv.overdue) return html`<span className="pill overdue">overdue</span>`;
    return html`<span className=${"pill " + inv.status}>${inv.status}</span>`;
  }

  function Stat({ label, value, highlight }) {
    return html`<div className=${"card stat" + (highlight ? " hl" : "")}><span className="muted small">${label}</span><b>${value}</b></div>`;
  }

  /* ---------- New invoice form ---------- */
  const emptyLine = () => ({ description: "", quantity: 1, unit_price: 0 });

  function NewInvoice({ currency, onCreated, onCancel }) {
    const [client, setClient] = useState("");
    const [email, setEmail] = useState("");
    const [lines, setLines] = useState([emptyLine()]);
    const [tax, setTax] = useState(18);
    const [days, setDays] = useState(14);
    const [notes, setNotes] = useState("");
    const [error, setError] = useState("");
    const [busy, setBusy] = useState(false);

    const subtotal = lines.reduce((s, l) => s + (l.description.trim() ? (Number(l.quantity) || 0) * (Number(l.unit_price) || 0) : 0), 0);
    const total = subtotal + subtotal * (Number(tax) || 0) / 100;

    const setLine = (i, key, val) => setLines(lines.map((l, j) => (j === i ? { ...l, [key]: val } : l)));

    async function submit(e) {
      e.preventDefault();
      setError("");
      setBusy(true);
      try {
        const items = lines
          .filter((l) => l.description.trim())
          .map((l) => ({ description: l.description, quantity: Number(l.quantity), unit_price: Number(l.unit_price) }));
        const inv = await api("/api/invoices", {
          method: "POST",
          body: JSON.stringify({ client_name: client, client_email: email, items, tax_percent: Number(tax), due_in_days: Number(days), notes }),
        });
        onCreated(inv);
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
    }

    return html`
      <form className="card" onSubmit=${submit} style=${{ marginBottom: "16px" }} id="new-invoice-form">
        <h2>New invoice</h2>
        ${error && html`<div className="alert err">${error}</div>`}
        <div className="grid">
          <p><label>Client name</label><input id="nf-client" value=${client} onChange=${(e) => setClient(e.target.value)} required /></p>
          <p><label>Client email</label><input id="nf-email" type="email" value=${email} onChange=${(e) => setEmail(e.target.value)} /></p>
          <p><label>Tax %</label><input type="number" min="0" max="100" step="0.01" value=${tax} onChange=${(e) => setTax(e.target.value)} /></p>
          <p><label>Due in (days)</label><input type="number" min="0" max="365" value=${days} onChange=${(e) => setDays(e.target.value)} /></p>
        </div>
        <div style=${{ overflowX: "auto" }}>
          <table>
            <thead><tr><th>Description</th><th className="num" style=${{ width: "100px" }}>Qty</th><th className="num" style=${{ width: "140px" }}>Unit price</th><th className="num" style=${{ width: "120px" }}>Amount</th><th></th></tr></thead>
            <tbody>
              ${lines.map((l, i) => html`
                <tr key=${i}>
                  <td><input className="nf-desc" value=${l.description} placeholder="e.g. Design work (per day)" onChange=${(e) => setLine(i, "description", e.target.value)} /></td>
                  <td><input className="nf-qty" type="number" min="0" step="any" value=${l.quantity} onChange=${(e) => setLine(i, "quantity", e.target.value)} /></td>
                  <td><input className="nf-price" type="number" min="0" step="0.01" value=${l.unit_price} onChange=${(e) => setLine(i, "unit_price", e.target.value)} /></td>
                  <td className="num">${l.description.trim() ? money((Number(l.quantity) || 0) * (Number(l.unit_price) || 0)) : ""}</td>
                  <td className="num">${lines.length > 1 && html`<button type="button" className="linkbtn" onClick=${() => setLines(lines.filter((_, j) => j !== i))}>Remove</button>`}</td>
                </tr>`)}
            </tbody>
          </table>
        </div>
        <p><button type="button" className="btn ghost" id="nf-add" onClick=${() => setLines([...lines, emptyLine()])}>+ Add line</button></p>
        <p><label>Notes for the client</label><textarea rows="2" value=${notes} onChange=${(e) => setNotes(e.target.value)}></textarea></p>
        <div className="formfoot">
          <div><span className="muted small">Total</span><br /><b style=${{ fontSize: "22px" }} id="nf-total">${currency} ${money(total)}</b></div>
          <div>
            <button type="button" className="btn ghost" onClick=${onCancel}>Cancel</button>
            <button type="submit" className="btn" id="nf-submit" disabled=${busy}>${busy ? "Creating..." : "Create invoice"}</button>
          </div>
        </div>
      </form>`;
  }

  /* ---------- Main dashboard ---------- */
  function Dashboard() {
    const [me, setMe] = useState(null);
    const [data, setData] = useState(null);
    const [error, setError] = useState("");
    const [filter, setFilter] = useState("all");
    const [search, setSearch] = useState("");
    const [showNew, setShowNew] = useState(false);
    const [flash, setFlash] = useState(new URLSearchParams(location.search).get("welcome") ? "Welcome to InvoiceLink! Create your first invoice, or copy your private Claude link below." : "");
    const [copied, setCopied] = useState(false);

    const load = useCallback(async () => {
      try {
        const [m, d] = await Promise.all([api("/api/me"), api("/api/invoices")]);
        setMe(m);
        setData(d);
        setError("");
      } catch (err) {
        setError(err.message);
      }
    }, []);

    useEffect(() => {
      load();
      const t = setInterval(load, 30000); // keep views and payments fresh
      return () => clearInterval(t);
    }, [load]);

    const owner = me && me.role === "owner";

    const shown = useMemo(() => {
      if (!data) return [];
      const q = search.trim().toLowerCase();
      return data.invoices.filter((inv) => {
        if (filter === "unpaid" && inv.status === "paid") return false;
        if (filter === "overdue" && !inv.overdue) return false;
        if (filter === "paid" && inv.status !== "paid") return false;
        if (filter === "confirm" && !inv.client_says_paid) return false;
        return !q || inv.number.toLowerCase().includes(q) || inv.client_name.toLowerCase().includes(q);
      });
    }, [data, filter, search]);

    async function setStatus(inv, status) {
      try {
        await api(`/api/invoices/${inv.id}/status`, { method: "POST", body: JSON.stringify({ status }) });
        setFlash(status === "paid" ? `${inv.number} confirmed as paid.` : `${inv.number} moved back to ${status}.`);
        load();
      } catch (err) {
        setError(err.message);
      }
    }

    function reminderLink(inv) {
      const subject = `Reminder: invoice ${inv.number} (${inv.currency} ${money(inv.total)})`;
      const body = `Hi ${inv.client_name},\n\nA friendly reminder that invoice ${inv.number} for ${inv.currency} ${money(inv.total)} ` +
        `${inv.overdue ? "was due on " + inv.due_date : "is due on " + inv.due_date}.\n\nYou can view and pay it here: ${inv.public_url}\n\nThank you,\n${me.business_name}`;
      return `mailto:${encodeURIComponent(inv.client_email)}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
    }

    async function copyLink() {
      try {
        await navigator.clipboard.writeText(me.mcp_url);
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      } catch (e) { /* user can still select the text */ }
    }

    if (error && !data) return html`<div className="alert err">Couldn't load your invoices: ${error}</div>`;
    if (!data || !me) return html`<p className="muted">Loading your invoices...</p>`;
    const s = data.stats;
    const filters = [["all", "All"], ["unpaid", "Unpaid"], ["overdue", "Overdue"], ["confirm", "To confirm"], ["paid", "Paid"]];

    return html`
      <div id="react-dashboard">
        <div className="titlerow">
          <h1>Invoices <span className="muted" style=${{ fontSize: "16px", fontWeight: 400 }}>· ${me.business_name}</span></h1>
          ${owner && !showNew && html`<button className="btn" id="new-invoice" onClick=${() => { setShowNew(true); setFlash(""); }}>+ New invoice</button>`}
        </div>
        ${!owner && html`<p className="alert ok">You have <b>read-only</b> access to this account.</p>`}
        ${flash && html`<div className="alert ok" id="flash">${flash}</div>`}
        ${error && html`<div className="alert err">${error}</div>`}
        ${s.to_confirm > 0 && html`<div className="alert warn" id="confirm-banner">
            ${s.to_confirm} client${s.to_confirm > 1 ? "s say" : " says"} they've paid. Check your account and confirm below.
            <button className="linkbtn" onClick=${() => setFilter("confirm")}>Show them</button></div>`}

        ${showNew && html`<${NewInvoice} currency=${me.currency}
            onCancel=${() => setShowNew(false)}
            onCreated=${(inv) => { setShowNew(false); setFlash(`${inv.number} created for ${inv.client_name}: ${inv.currency} ${money(inv.total)}.`); load(); }} />`}

        <div className="stats" style=${{ margin: "16px 0" }}>
          <${Stat} label="Waiting to be paid" value=${money(s.unpaid)} />
          <${Stat} label="Paid" value=${money(s.paid)} />
          <${Stat} label="Overdue" value=${s.overdue} highlight=${s.overdue > 0} />
          <${Stat} label="To confirm" value=${s.to_confirm} highlight=${s.to_confirm > 0} />
        </div>

        <div className="card">
          <div className="toolbar">
            <div className="tabs" role="tablist">
              ${filters.map(([k, label]) => html`<button key=${k} role="tab" aria-selected=${filter === k}
                  className=${"tab" + (filter === k ? " on" : "")} onClick=${() => setFilter(k)}>${label}</button>`)}
            </div>
            <input className="search" placeholder="Search client or number" value=${search} onChange=${(e) => setSearch(e.target.value)} />
          </div>
          ${shown.length === 0
            ? html`<p className="muted" style=${{ padding: "12px 4px" }}>${data.invoices.length === 0
                ? (owner ? "No invoices yet. Click “+ New invoice”, or ask Claude: “Create an invoice for Acme for 3 days of design at ₹8,000 a day with 18% GST.”" : "No invoices yet.")
                : "No invoices match this filter."}</p>`
            : html`<div style=${{ overflowX: "auto" }}><table id="invoice-table">
                <thead><tr><th>Number</th><th>Client</th><th className="num">Total</th><th>Status</th><th className="hide-sm">Due</th><th className="num hide-sm">Views</th><th className="num">Actions</th></tr></thead>
                <tbody>
                  ${shown.map((inv) => html`
                    <tr key=${inv.id} data-number=${inv.number}>
                      <td><a href=${"/invoices/" + inv.id}>${inv.number}</a></td>
                      <td>${inv.client_name}</td>
                      <td className="num">${inv.currency} ${money(inv.total)}</td>
                      <td><${StatusPill} inv=${inv} /></td>
                      <td className="hide-sm">${inv.due_date}</td>
                      <td className="num hide-sm">${inv.views}</td>
                      <td className="num actions">
                        ${owner && inv.client_says_paid && html`
                          <button className="btn small confirm" onClick=${() => setStatus(inv, "paid")}>Confirm paid</button>
                          <button className="linkbtn" onClick=${() => setStatus(inv, "sent")}>Not received</button>`}
                        ${owner && !inv.client_says_paid && inv.status !== "paid" && inv.client_email && html`
                          <a className="linkbtn" href=${reminderLink(inv)}
                             onClick=${() => api(`/api/invoices/${inv.id}/reminded`, { method: "POST" }).catch(() => {})}>Remind</a>`}
                        <a className="linkbtn" href=${"/i/" + inv.token} target="_blank" rel="noopener">Client view</a>
                      </td>
                    </tr>`)}
                </tbody>
              </table></div>`}
        </div>

        ${owner && html`
          <div className="card" style=${{ marginTop: "16px" }}>
            <h2>Your private Claude link</h2>
            <p className="small muted">In Claude: <b>Customize → Connectors → Add custom connector</b>, paste this link, choose no sign-in. Keep it secret. You can reset it in <a href="/settings">Settings</a>.</p>
            <div className="copyrow"><code id="mcp">${me.mcp_url}</code><button className="btn ghost" type="button" onClick=${copyLink}>${copied ? "Copied" : "Copy"}</button></div>
          </div>`}
      </div>`;
  }

  const root = document.getElementById("root");
  if (root) ReactDOM.createRoot(root).render(html`<${Dashboard} />`);
}
