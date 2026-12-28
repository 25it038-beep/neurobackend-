import React, { useCallback, useEffect, useState } from "react";
import { api, clearTokens, hasSession, loginAdmin, logoutAdmin } from "./api";
import type {
  AdminUserRow,
  AuditRow,
  AuthUser,
  ModelRow,
  OverviewData,
  PaymentRow,
  ProviderRow,
  RateLimitRow,
  ReleaseRow,
  SubscriptionRow,
  UsageRow,
  WebhookRow,
} from "./types";

type Tab =
  | "overview"
  | "users"
  | "subscriptions"
  | "usage"
  | "payments"
  | "providers"
  | "models"
  | "ratelimits"
  | "releases"
  | "audit";

const NAV: { id: Tab; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "users", label: "Users & Tokens" },
  { id: "subscriptions", label: "Subscriptions" },
  { id: "usage", label: "AI Usage & Cost" },
  { id: "payments", label: "Payments & Webhooks" },
  { id: "providers", label: "AI Providers" },
  { id: "models", label: "Model Config" },
  { id: "ratelimits", label: "Rate Limits" },
  { id: "releases", label: "App Releases" },
  { id: "audit", label: "Audit Logs" },
];

const fmtInt = (n: number) => Number(n || 0).toLocaleString();
const fmtInr = (paise: number) => `₹${(Number(paise || 0) / 100).toLocaleString("en-IN", { minimumFractionDigits: 2 })}`;
const fmtDate = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : "—");

export default function App() {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [booting, setBooting] = useState(true);
  const [tab, setTab] = useState<Tab>("overview");
  const [banner, setBanner] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);

  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [users, setUsers] = useState<AdminUserRow[]>([]);
  const [userSearch, setUserSearch] = useState("");
  const [subs, setSubs] = useState<SubscriptionRow[]>([]);
  const [usage, setUsage] = useState<UsageRow[]>([]);
  const [payments, setPayments] = useState<PaymentRow[]>([]);
  const [webhooks, setWebhooks] = useState<WebhookRow[]>([]);
  const [providers, setProviders] = useState<ProviderRow[]>([]);
  const [models, setModels] = useState<ModelRow[]>([]);
  const [rateLimits, setRateLimits] = useState<RateLimitRow[]>([]);
  const [releases, setReleases] = useState<ReleaseRow[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditRow[]>([]);

  // Inline forms
  const [adjForm, setAdjForm] = useState({ user_id: "", bucket: "purchased", amount: "10000", reason: "" });
  const [provForm, setProvForm] = useState({ slug: "", name: "", provider_type: "neuro", base_url: "https://integrate.api.nvidia.com/v1", api_key: "" });
  const [relForm, setRelForm] = useState({
    version: "",
    channel: "stable",
    file_name: "",
    download_url: "",
    file_size: "0",
    sha256: "",
    authenticode_signed: true,
    mandatory: false,
    release_notes: "",
    is_published: false,
  });

  const notify = (kind: "ok" | "err", text: string) => setBanner({ kind, text });

  const loadTab = useCallback(async (active: Tab, search = "") => {
    setBanner(null);
    try {
      switch (active) {
        case "overview":
          setOverview(await api<OverviewData>("/api/v1/admin/overview"));
          break;
        case "users": {
          const res = await api<{ items: AdminUserRow[] }>(
            `/api/v1/admin/users?search=${encodeURIComponent(search)}`,
          );
          setUsers(res.items);
          break;
        }
        case "subscriptions": {
          const res = await api<{ items: SubscriptionRow[] }>("/api/v1/admin/subscriptions");
          setSubs(res.items);
          break;
        }
        case "usage": {
          const res = await api<{ items: UsageRow[] }>("/api/v1/admin/ai-usage");
          setUsage(res.items);
          break;
        }
        case "payments": {
          const res = await api<{ items: PaymentRow[]; webhooks: WebhookRow[] }>("/api/v1/admin/payments");
          setPayments(res.items);
          setWebhooks(res.webhooks);
          break;
        }
        case "providers": {
          const res = await api<{ items: ProviderRow[] }>("/api/v1/admin/providers");
          setProviders(res.items);
          break;
        }
        case "models": {
          const res = await api<{ items: ModelRow[] }>("/api/v1/admin/models");
          setModels(res.items);
          break;
        }
        case "ratelimits": {
          const res = await api<{ items: RateLimitRow[] }>("/api/v1/admin/rate-limits");
          setRateLimits(res.items);
          break;
        }
        case "releases": {
          const res = await api<{ items: ReleaseRow[] }>("/api/v1/admin/releases");
          setReleases(res.items);
          break;
        }
        case "audit": {
          const res = await api<{ items: AuditRow[] }>("/api/v1/admin/audit-logs");
          setAuditLogs(res.items);
          break;
        }
      }
    } catch (err) {
      notify("err", err instanceof Error ? err.message : "Failed to load data.");
    }
  }, []);

  useEffect(() => {
    (async () => {
      if (!hasSession()) {
        setBooting(false);
        return;
      }
      try {
        const me = await api<{ user: AuthUser }>("/api/v1/account/me");
        if (["admin", "superadmin"].includes(me.user.role)) {
          setUser(me.user);
        } else {
          clearTokens();
        }
      } catch {
        clearTokens();
      } finally {
        setBooting(false);
      }
    })();
  }, []);

  useEffect(() => {
    if (user) loadTab(tab, userSearch);
  }, [user, tab]); // eslint-disable-line react-hooks/exhaustive-deps

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoginBusy(true);
    setBanner(null);
    try {
      const u = await loginAdmin(email, password);
      setUser(u);
      setPassword("");
    } catch (err) {
      notify("err", err instanceof Error ? err.message : "Login failed.");
    } finally {
      setLoginBusy(false);
    }
  };

  if (booting) return <div className="login-shell"><div className="brand-sub">Loading NEURO Cloud…</div></div>;

  if (!user) {
    return (
      <div className="login-shell">
        <form className="login-card" onSubmit={handleLogin}>
          <div className="brand-row">
            <div className="eyes"><div className="eye" /><div className="eye" /></div>
            <div>
              <div className="brand-title">NEURO CLOUD</div>
              <div className="brand-sub">Admin Control Center · HS AI Solutions</div>
            </div>
          </div>
          {banner && <div className={`banner ${banner.kind}`}>{banner.text}</div>}
          <label className="field">
            <span>Admin Email</span>
            <input className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
          </label>
          <label className="field">
            <span>Password</span>
            <input className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          </label>
          <button className="btn primary" type="submit" disabled={loginBusy}>
            {loginBusy ? "Signing in…" : "Sign in to Control Center"}
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand-row" style={{ padding: "4px 8px 14px" }}>
          <div className="eyes"><div className="eye" /><div className="eye" /></div>
          <div>
            <div className="brand-title" style={{ fontSize: 15 }}>NEURO CLOUD</div>
            <div className="brand-sub">Control Center</div>
          </div>
        </div>
        {NAV.map((n) => (
          <button
            key={n.id}
            className={`nav-btn ${tab === n.id ? "active" : ""}`}
            onClick={() => setTab(n.id)}
          >
            {n.label}
          </button>
        ))}
        <div className="sidebar-footer">
          <div className="brand-sub" style={{ fontSize: 12 }}>
            {user.email} <span className="badge ok" style={{ marginLeft: 4 }}>{user.role}</span>
          </div>
          <button className="btn small" onClick={async () => { await logoutAdmin(); setUser(null); }}>
            Sign out
          </button>
        </div>
      </aside>

      <main className="main-area">
        <div className="page-header">
          <div>
            <h1 className="page-title">{NAV.find((n) => n.id === tab)?.label}</h1>
            <div className="page-sub">Live data from NEURO Cloud PostgreSQL API</div>
          </div>
          <button className="btn small" onClick={() => loadTab(tab, userSearch)}>Refresh</button>
        </div>

        {banner && <div className={`banner ${banner.kind}`}>{banner.text}</div>}

        {tab === "overview" && overview && (
          <>
            <div className="kpi-grid">
              <div className="card">
                <div className="kpi-label">Registered Users</div>
                <div className="kpi-value">{fmtInt(overview.users.total)}</div>
                <div className="kpi-foot">{fmtInt(overview.users.active_devices)} active devices</div>
              </div>
              <div className="card">
                <div className="kpi-label">Active Users (24h AI)</div>
                <div className="kpi-value">{fmtInt(overview.users.active_ai_24h)}</div>
                <div className="kpi-foot">{fmtInt(overview.users.active_login_7d)} logged in (7d)</div>
              </div>
              <div className="card">
                <div className="kpi-label">Active Subscriptions</div>
                <div className="kpi-value">{fmtInt(overview.subscriptions.total_active)}</div>
                <div className="kpi-foot">
                  {Object.entries(overview.subscriptions.by_plan).map(([k, v]) => `${k}: ${v}`).join(" · ") || "none"}
                </div>
              </div>
              <div className="card">
                <div className="kpi-label">Tokens Consumed (30d)</div>
                <div className="kpi-value">{fmtInt(overview.ai.tokens_consumed_30d)}</div>
                <div className="kpi-foot">{fmtInt(overview.ai.requests_30d)} requests (30d)</div>
              </div>
              <div className="card">
                <div className="kpi-label">Provider Spend (30d)</div>
                <div className="kpi-value">${overview.ai.provider_cost_usd_30d.toFixed(4)}</div>
                <div className="kpi-foot">{overview.ai.enabled_providers} providers · {overview.ai.enabled_models} models</div>
              </div>
              <div className="card">
                <div className="kpi-label">Net Revenue (30d)</div>
                <div className="kpi-value">{fmtInr(overview.revenue.net_30d_paise)}</div>
                <div className="kpi-foot">Total: {fmtInr(overview.revenue.net_total_paise)}</div>
              </div>
            </div>
          </>
        )}

        {tab === "users" && (
          <>
            <div className="card" style={{ marginBottom: 16 }}>
              <div className="kpi-label">Adjust User Token Balance</div>
              <div className="row">
                <input className="input" placeholder="User ID" value={adjForm.user_id} onChange={(e) => setAdjForm({ ...adjForm, user_id: e.target.value })} style={{ minWidth: 260 }} />
                <select value={adjForm.bucket} onChange={(e) => setAdjForm({ ...adjForm, bucket: e.target.value })}>
                  <option value="purchased">Purchased</option>
                  <option value="subscription">Subscription</option>
                </select>
                <input className="input" type="number" value={adjForm.amount} onChange={(e) => setAdjForm({ ...adjForm, amount: e.target.value })} style={{ width: 120 }} />
                <input className="input" placeholder="Reason" value={adjForm.reason} onChange={(e) => setAdjForm({ ...adjForm, reason: e.target.value })} style={{ minWidth: 200 }} />
                <button className="btn primary small" onClick={async () => {
                  try {
                    await api("/api/v1/admin/tokens/adjust", {
                      method: "POST",
                      body: JSON.stringify({ ...adjForm, amount: Number(adjForm.amount) }),
                    });
                    notify("ok", "Token balance adjusted.");
                    loadTab("users", userSearch);
                  } catch (err) {
                    notify("err", err instanceof Error ? err.message : "Adjustment failed.");
                  }
                }}>Apply</button>
              </div>
            </div>
            <div className="row" style={{ marginBottom: 12 }}>
              <input className="input" placeholder="Search email or name…" value={userSearch} onChange={(e) => setUserSearch(e.target.value)} />
              <button className="btn small" onClick={() => loadTab("users", userSearch)}>Search</button>
            </div>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Email</th><th>Role</th><th>Plan</th><th>Sub Tokens</th><th>Purchased</th><th>Status</th><th>Actions</th></tr></thead>
                <tbody>
                  {users.map((u) => (
                    <tr key={u.id}>
                      <td><div>{u.email}</div><div className="mono" style={{ color: "var(--faint)" }}>{u.id}</div></td>
                      <td><span className="badge">{u.role}</span></td>
                      <td>{u.plan_name}</td>
                      <td className="mono">{fmtInt(u.subscription_balance)}</td>
                      <td className="mono">{fmtInt(u.purchased_balance)}</td>
                      <td><span className={`badge ${u.status === "active" ? "ok" : "err"}`}>{u.status}</span></td>
                      <td className="row">
                        <button className="btn small" onClick={() => setAdjForm({ ...adjForm, user_id: u.id })}>Adjust</button>
                        <button className="btn small danger" onClick={async () => {
                          const next = u.status === "active" ? "suspended" : "active";
                          await api(`/api/v1/admin/users/${u.id}`, { method: "PATCH", body: JSON.stringify({ status: next }) });
                          loadTab("users", userSearch);
                        }}>{u.status === "active" ? "Suspend" : "Activate"}</button>
                      </td>
                    </tr>
                  ))}
                  {!users.length && <tr><td colSpan={7} className="empty">No users found.</td></tr>}
                </tbody>
              </table>
            </div>
          </>
        )}

        {tab === "subscriptions" && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>User</th><th>Plan</th><th>Status</th><th>Provider</th><th>Period End</th></tr></thead>
              <tbody>
                {subs.map((s) => (
                  <tr key={s.id}>
                    <td>{s.user_email}</td><td>{s.plan_name}</td>
                    <td><span className={`badge ${s.status === "active" ? "ok" : "warn"}`}>{s.status}</span></td>
                    <td>{s.provider}</td><td>{fmtDate(s.current_period_end)}</td>
                  </tr>
                ))}
                {!subs.length && <tr><td colSpan={5} className="empty">No subscriptions yet.</td></tr>}
              </tbody>
            </table>
          </div>
        )}

        {tab === "usage" && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Time</th><th>User</th><th>Model</th><th>Status</th><th>Prompt</th><th>Comp</th><th>Charged</th><th>Cost USD</th><th>Latency</th></tr></thead>
              <tbody>
                {usage.map((r) => (
                  <tr key={r.id}>
                    <td>{fmtDate(r.created_at)}</td><td>{r.user_email}</td><td className="mono">{r.model_id}</td>
                    <td><span className={`badge ${r.status === "completed" ? "ok" : "err"}`}>{r.status}</span></td>
                    <td className="mono">{fmtInt(r.prompt_tokens)}</td><td className="mono">{fmtInt(r.completion_tokens)}</td>
                    <td className="mono">{fmtInt(r.neuro_tokens_charged)}</td><td className="mono">${r.provider_cost_usd.toFixed(5)}</td>
                    <td className="mono">{r.latency_ms}ms</td>
                  </tr>
                ))}
                {!usage.length && <tr><td colSpan={9} className="empty">No AI requests recorded yet.</td></tr>}
              </tbody>
            </table>
          </div>
        )}

        {tab === "payments" && (
          <>
            <div className="table-wrap" style={{ marginBottom: 18 }}>
              <table>
                <thead><tr><th>Date</th><th>User</th><th>Item</th><th>Amount</th><th>Mode</th><th>Status</th><th>Order / Payment</th><th>Tokens</th></tr></thead>
                <tbody>
                  {payments.map((p) => (
                    <tr key={p.id}>
                      <td>{fmtDate(p.created_at)}</td><td>{p.user_email}</td>
                      <td>{p.kind}: {p.reference_code}</td><td className="mono">{fmtInr(p.amount_paise)}</td>
                      <td><span className={`badge ${p.mode === "test" ? "warn" : "ok"}`}>{p.mode}</span></td>
                      <td><span className={`badge ${p.status === "captured" ? "ok" : "warn"}`}>{p.status}</span></td>
                      <td className="mono">{p.razorpay_order_id || "—"}<br />{p.razorpay_payment_id || ""}</td>
                      <td className="mono">{fmtInt(p.tokens_granted)}</td>
                    </tr>
                  ))}
                  {!payments.length && <tr><td colSpan={8} className="empty">No payments recorded yet.</td></tr>}
                </tbody>
              </table>
            </div>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Webhook Time</th><th>Event</th><th>Event ID</th><th>Signature</th><th>Status</th><th>Error</th></tr></thead>
                <tbody>
                  {webhooks.map((w) => (
                    <tr key={w.id}>
                      <td>{fmtDate(w.received_at)}</td><td className="mono">{w.event_type}</td><td className="mono">{w.event_id}</td>
                      <td><span className={`badge ${w.signature_valid ? "ok" : "err"}`}>{w.signature_valid ? "valid" : "invalid"}</span></td>
                      <td>{w.status}</td><td>{w.error_message || "—"}</td>
                    </tr>
                  ))}
                  {!webhooks.length && <tr><td colSpan={6} className="empty">No webhooks received yet.</td></tr>}
                </tbody>
              </table>
            </div>
          </>
        )}

        {tab === "providers" && (
          <>
            <div className="card" style={{ marginBottom: 16 }}>
              <div className="kpi-label">Add AI Provider (API Key Encrypted at Rest)</div>
              <div className="row">
                <input className="input" placeholder="slug (e.g. openai)" value={provForm.slug} onChange={(e) => setProvForm({ ...provForm, slug: e.target.value })} />
                <input className="input" placeholder="Display Name" value={provForm.name} onChange={(e) => setProvForm({ ...provForm, name: e.target.value })} />
                <select value={provForm.provider_type} onChange={(e) => setProvForm({ ...provForm, provider_type: e.target.value })}>
                  <option value="neuro">neuro</option><option value="openai">openai</option>
                  <option value="openrouter">openrouter</option><option value="deepseek">deepseek</option>
                  <option value="custom">custom</option>
                </select>
                <input className="input" placeholder="Base URL" value={provForm.base_url} onChange={(e) => setProvForm({ ...provForm, base_url: e.target.value })} style={{ minWidth: 250 }} />
                <input className="input" type="password" placeholder="API Key" value={provForm.api_key} onChange={(e) => setProvForm({ ...provForm, api_key: e.target.value })} />
                <button className="btn primary small" onClick={async () => {
                  try {
                    await api("/api/v1/admin/providers", { method: "POST", body: JSON.stringify(provForm) });
                    setProvForm({ slug: "", name: "", provider_type: "neuro", base_url: "", api_key: "" });
                    notify("ok", "Provider added.");
                    loadTab("providers");
                  } catch (err) {
                    notify("err", err instanceof Error ? err.message : "Failed.");
                  }
                }}>Add</button>
              </div>
            </div>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Slug</th><th>Name</th><th>Type</th><th>Base URL</th><th>Key Hint</th><th>Status</th><th>Action</th></tr></thead>
                <tbody>
                  {providers.map((p) => (
                    <tr key={p.id}>
                      <td className="mono">{p.slug}</td><td>{p.name}</td><td>{p.provider_type}</td>
                      <td className="mono">{p.base_url}</td>
                      <td className="mono">{p.has_api_key ? p.api_key_hint : "not set"}</td>
                      <td><span className={`badge ${p.enabled ? "ok" : "err"}`}>{p.enabled ? "enabled" : "disabled"}</span></td>
                      <td className="row">
                        <button className="btn small" onClick={async () => {
                          await api(`/api/v1/admin/providers/${p.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !p.enabled }) });
                          loadTab("providers");
                        }}>{p.enabled ? "Disable" : "Enable"}</button>
                        <button className="btn small" onClick={async () => {
                          const key = window.prompt(`Enter new API key for ${p.name}:`);
                          if (!key) return;
                          await api(`/api/v1/admin/providers/${p.id}`, { method: "PATCH", body: JSON.stringify({ api_key: key }) });
                          notify("ok", "API key rotated.");
                          loadTab("providers");
                        }}>Rotate Key</button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        {tab === "models" && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Model ID</th><th>Name</th><th>Provider</th><th>Tier</th><th>Mult (In/Out)</th><th>USD/1M (In/Out)</th><th>Default</th><th>Status</th><th>Action</th></tr></thead>
              <tbody>
                {models.map((m) => (
                  <tr key={m.id}>
                    <td className="mono">{m.model_id}</td><td>{m.display_name}</td><td>{m.provider_name}</td>
                    <td><span className="badge">{m.tier}</span></td>
                    <td className="mono">{m.input_token_multiplier}x / {m.output_token_multiplier}x</td>
                    <td className="mono">${m.input_cost_per_1m_usd} / ${m.output_cost_per_1m_usd}</td>
                    <td>{m.is_default ? <span className="badge ok">default</span> : "—"}</td>
                    <td><span className={`badge ${m.enabled ? "ok" : "err"}`}>{m.enabled ? "enabled" : "off"}</span></td>
                    <td className="row">
                      <button className="btn small" onClick={async () => {
                        await api(`/api/v1/admin/models/${m.id}`, { method: "PATCH", body: JSON.stringify({ enabled: !m.enabled }) });
                        loadTab("models");
                      }}>{m.enabled ? "Disable" : "Enable"}</button>
                      {!m.is_default && (
                        <button className="btn small" onClick={async () => {
                          await api(`/api/v1/admin/models/${m.id}`, { method: "PATCH", body: JSON.stringify({ is_default: true }) });
                          loadTab("models");
                        }}>Set Default</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {tab === "ratelimits" && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Scope</th><th>RPM</th><th>TPM</th><th>Concurrent</th><th>Description</th><th>Action</th></tr></thead>
              <tbody>
                {rateLimits.map((rl) => (
                  <tr key={rl.id}>
                    <td className="mono">{rl.scope}</td><td className="mono">{fmtInt(rl.requests_per_minute)}</td>
                    <td className="mono">{fmtInt(rl.tokens_per_minute)}</td><td className="mono">{rl.concurrent_requests}</td>
                    <td>{rl.description}</td>
                    <td>
                      <button className="btn small" onClick={async () => {
                        const rpm = window.prompt(`New RPM for ${rl.scope}:`, String(rl.requests_per_minute));
                        if (!rpm) return;
                        await api(`/api/v1/admin/rate-limits/${encodeURIComponent(rl.scope)}`, {
                          method: "PATCH",
                          body: JSON.stringify({
                            requests_per_minute: Number(rpm),
                            tokens_per_minute: rl.tokens_per_minute,
                            concurrent_requests: rl.concurrent_requests,
                          }),
                        });
                        loadTab("ratelimits");
                      }}>Edit RPM</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {tab === "releases" && (
          <>
            <div className="card" style={{ marginBottom: 16 }}>
              <div className="kpi-label">Register Signed Desktop Release</div>
              <div className="grid-2">
                <input className="input" placeholder="Version (e.g. 2.1.0)" value={relForm.version} onChange={(e) => setRelForm({ ...relForm, version: e.target.value })} />
                <select value={relForm.channel} onChange={(e) => setRelForm({ ...relForm, channel: e.target.value })}>
                  <option value="stable">stable</option><option value="beta">beta</option>
                </select>
                <input className="input" placeholder="File name (NEURO-Setup-2.1.0.exe)" value={relForm.file_name} onChange={(e) => setRelForm({ ...relForm, file_name: e.target.value })} />
                <input className="input" placeholder="Signed download URL (HTTPS)" value={relForm.download_url} onChange={(e) => setRelForm({ ...relForm, download_url: e.target.value })} />
                <input className="input" placeholder="SHA-256 (64 hex chars)" value={relForm.sha256} onChange={(e) => setRelForm({ ...relForm, sha256: e.target.value })} />
                <input className="input" type="number" placeholder="File size (bytes)" value={relForm.file_size} onChange={(e) => setRelForm({ ...relForm, file_size: e.target.value })} />
              </div>
              <div className="row" style={{ marginTop: 10 }}>
                <label className="row"><input type="checkbox" checked={relForm.authenticode_signed} onChange={(e) => setRelForm({ ...relForm, authenticode_signed: e.target.checked })} /> Authenticode signed</label>
                <label className="row"><input type="checkbox" checked={relForm.mandatory} onChange={(e) => setRelForm({ ...relForm, mandatory: e.target.checked })} /> Mandatory</label>
                <label className="row"><input type="checkbox" checked={relForm.is_published} onChange={(e) => setRelForm({ ...relForm, is_published: e.target.checked })} /> Publish now</label>
                <button className="btn primary small" onClick={async () => {
                  try {
                    await api("/api/v1/admin/releases", {
                      method: "POST",
                      body: JSON.stringify({ ...relForm, file_size: Number(relForm.file_size) }),
                    });
                    notify("ok", "Release created.");
                    loadTab("releases");
                  } catch (err) {
                    notify("err", err instanceof Error ? err.message : "Failed.");
                  }
                }}>Create Release</button>
              </div>
            </div>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Version</th><th>Channel</th><th>File</th><th>SHA-256</th><th>Signed</th><th>Mandatory</th><th>Status</th><th>Action</th></tr></thead>
                <tbody>
                  {releases.map((r) => (
                    <tr key={r.id}>
                      <td className="mono">{r.version}</td><td>{r.channel}</td><td>{r.file_name}</td>
                      <td className="mono">{r.sha256.slice(0, 12)}…</td>
                      <td>{r.authenticode_signed ? "yes" : "no"}</td>
                      <td>{r.mandatory ? <span className="badge warn">yes</span> : "no"}</td>
                      <td><span className={`badge ${r.is_published ? "ok" : "warn"}`}>{r.is_published ? "published" : "draft"}</span></td>
                      <td>
                        <button className="btn small" onClick={async () => {
                          await api(`/api/v1/admin/releases/${r.id}`, { method: "PATCH", body: JSON.stringify({ is_published: !r.is_published }) });
                          loadTab("releases");
                        }}>{r.is_published ? "Unpublish" : "Publish"}</button>
                      </td>
                    </tr>
                  ))}
                  {!releases.length && <tr><td colSpan={8} className="empty">No releases registered yet.</td></tr>}
                </tbody>
              </table>
            </div>
          </>
        )}

        {tab === "audit" && (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>IP</th><th>Details</th></tr></thead>
              <tbody>
                {auditLogs.map((a) => (
                  <tr key={a.id}>
                    <td>{fmtDate(a.created_at)}</td>
                    <td>{a.actor_email || "system"} ({a.actor_role || "—"})</td>
                    <td className="mono">{a.action}</td>
                    <td className="mono">{a.target_type}:{a.target_id}</td>
                    <td className="mono">{a.ip_address || "—"}</td>
                    <td className="mono">{a.after_json ? JSON.stringify(a.after_json).slice(0, 90) : "—"}</td>
                  </tr>
                ))}
                {!auditLogs.length && <tr><td colSpan={6} className="empty">No audit logs recorded yet.</td></tr>}
              </tbody>
            </table>
          </div>
        )}
      </main>
    </div>
  );
}
