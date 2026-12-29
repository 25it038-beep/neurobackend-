/* NEURO Cloud — Clerk-Only Auth Gate (Persistent Session) & Render Backend Allocator
 * - Sign in ONCE with Clerk (no custom email/password login, no API keys/secrets in EXE).
 * - After Clerk RS256 verification on Render, exchanges for a 30-day rotating device-bound
 *   refresh token so reopening NEURO.exe stays signed in automatically!
 * - Blocks ALL access to default model/prompt/UI until auth is verified (no bypass).
 * - Displays Clerk user's name right above the prompt:
 *     "Let's cook, <Name>" | "Hi <Name> — ready to build?" | "What's today, <Name>?"
 */
(function () {
  "use strict";

  const CLOUD_URL = "https://neuro-cloud-api-2nio.onrender.com";
  const HOSTED_CLERK_URL = CLOUD_URL + "/auth/clerk";
  const STORAGE_REFRESH_TOKEN = "neuro_clerk_refresh_token";
  const STORAGE_GREETING_IDX = "neuro_greeting_style";
  const STORAGE_MODEL = "neuro_cloud_selected_model";
  const STORAGE_DEVICE_ID = "neuro_device_fp";

  function getDevicePayload() {
    let fp = localStorage.getItem(STORAGE_DEVICE_ID);
    if (!fp) {
      fp = "nc-" + (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(36).slice(2) + Date.now().toString(36));
      localStorage.setItem(STORAGE_DEVICE_ID, fp);
    }
    return {
      fingerprint: fp,
      name: "NEURO Desktop",
      platform: "win32",
      arch: "x64",
      app_version: "2.5.1",
    };
  }

  const state = {
    accessToken: "",
    accessExpiresAt: 0,
    refreshToken: localStorage.getItem(STORAGE_REFRESH_TOKEN) || "",
    profile: null,
    models: [],
    selectedModel: localStorage.getItem(STORAGE_MODEL) || "",
    greetingIdx: Number(localStorage.getItem(STORAGE_GREETING_IDX) || 0) % 3,
    modalOpen: false,
  };

  function esc(s) {
    return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function firstName() {
    const u = state.profile?.user;
    if (!u) return "";
    const full = String(u.full_name || "").trim();
    if (full) return full.split(/\s+/)[0];
    const email = String(u.email || "").trim();
    return email ? email.split("@")[0] : "";
  }

  function greetingText() {
    const name = firstName() || "Creator";
    const styles = [
      `Let's cook, <span class="nc-name">${esc(name)}</span>`,
      `Hi <span class="nc-name">${esc(name)}</span>`,
      `What's today, <span class="nc-name">${esc(name)}</span>?`,
    ];
    return styles[state.greetingIdx % styles.length];
  }

  function setLocked(locked) {
    document.body.classList.toggle("nc-locked", Boolean(locked));
  }

  async function rawFetch(path, opts = {}, token = "") {
    const dev = getDevicePayload();
    const headers = {
      Accept: "application/json",
      "X-Device-Fingerprint": dev.fingerprint,
      "X-Device-Name": dev.name,
      ...(opts.headers || {}),
    };
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    if (token) headers.Authorization = "Bearer " + token;
    const resp = await fetch(CLOUD_URL + path, {
      method: opts.method || "GET",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
    const text = await resp.text();
    let json = null;
    try { json = text ? JSON.parse(text) : null; } catch {}
    if (!resp.ok) {
      const msg = json?.error?.message || json?.detail || `HTTP ${resp.status}`;
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = resp.status;
      throw err;
    }
    return json;
  }

  function syncTokenToLocalEngine(tok) {
    try {
      if (window.neuro && typeof window.neuro.syncCloudToken === "function") {
        window.neuro.syncCloudToken(String(tok || "")).catch(() => {});
      }
    } catch {}
  }

  function applyTokens(data) {
    if (data?.access_token) {
      state.accessToken = data.access_token;
      state.accessExpiresAt = Date.now() + Math.max(60, (Number(data.expires_in) || 900) - 30) * 1000;
      syncTokenToLocalEngine(state.accessToken);
    }
    if (data?.refresh_token) {
      state.refreshToken = data.refresh_token;
      localStorage.setItem(STORAGE_REFRESH_TOKEN, data.refresh_token);
    }
  }

  async function ensureAccessToken(forceRefresh = false) {
    if (!forceRefresh && state.accessToken && Date.now() < state.accessExpiresAt) {
      return state.accessToken;
    }
    const rt = state.refreshToken || localStorage.getItem(STORAGE_REFRESH_TOKEN) || "";
    if (!rt) throw new Error("Not signed in");
    const data = await rawFetch("/api/v1/auth/refresh", {
      method: "POST",
      body: { refresh_token: rt },
    });
    applyTokens(data);
    return state.accessToken;
  }

  async function cloudFetch(path, opts = {}) {
    const token = await ensureAccessToken();
    try {
      return await rawFetch(path, opts, token);
    } catch (err) {
      if (err.status === 401) {
        const refreshed = await ensureAccessToken(true);
        return await rawFetch(path, opts, refreshed);
      }
      throw err;
    }
  }

  function clearSession() {
    state.accessToken = "";
    state.accessExpiresAt = 0;
    state.refreshToken = "";
    state.profile = null;
    state.models = [];
    localStorage.removeItem(STORAGE_REFRESH_TOKEN);
    syncTokenToLocalEngine("");
    setLocked(true);
    state.modalOpen = true;
    renderUI();
  }

  async function loadAccountAndModels() {
    const me = await cloudFetch("/api/v1/account/me");
    const modelsRes = await cloudFetch("/api/v1/ai/models").catch(() => ({ data: [] }));
    state.profile = me;
    state.models = Array.isArray(modelsRes?.data) ? modelsRes.data : [];
    const accessible = state.models.filter((m) => m.accessible);
    if (!accessible.some((m) => m.id === state.selectedModel) && accessible.length) {
      state.selectedModel = accessible[0].id;
      localStorage.setItem(STORAGE_MODEL, state.selectedModel);
    }
    setLocked(false);
    renderUI();
    return me;
  }

  async function signInWithClerkToken(clerkToken) {
    const res = await rawFetch("/api/v1/auth/clerk/exchange", {
      method: "POST",
      body: { clerk_token: clerkToken, device: getDevicePayload() },
    });
    applyTokens(res);
    return await loadAccountAndModels();
  }

  function blockKeysWhileLocked(e) {
    if (!document.body.classList.contains("nc-locked")) return;
    if (e.target && e.target.closest && e.target.closest("#nc-modal-backdrop")) return;
    e.preventDefault();
    e.stopPropagation();
  }

  function buildUI() {
    if (document.getElementById("nc-cloud-pill")) return;

    const pill = document.createElement("button");
    pill.id = "nc-cloud-pill";
    pill.type = "button";
    pill.title = "NEURO Cloud Account (Clerk)";
    pill.addEventListener("click", () => {
      state.modalOpen = true;
      renderModal();
    });
    document.body.appendChild(pill);

    const greet = document.createElement("div");
    greet.id = "nc-greeting";
    greet.title = "Click to switch greeting";
    greet.addEventListener("click", () => {
      state.greetingIdx = (state.greetingIdx + 1) % 3;
      localStorage.setItem(STORAGE_GREETING_IDX, String(state.greetingIdx));
      renderGreeting();
    });
    document.body.appendChild(greet);

    const backdrop = document.createElement("div");
    backdrop.id = "nc-modal-backdrop";
    backdrop.hidden = true;
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop && state.profile) {
        state.modalOpen = false;
        backdrop.hidden = true;
      }
    });
    document.body.appendChild(backdrop);

    document.addEventListener("keydown", blockKeysWhileLocked, true);
    document.addEventListener("submit", blockKeysWhileLocked, true);
    setInterval(positionGreeting, 800);
    // Keep short-lived Render Bearer token fresh & live token balance updated every 10s
    setInterval(() => {
      if (state.profile && state.refreshToken && Date.now() > state.accessExpiresAt - 180000) {
        ensureAccessToken(true).catch(() => {});
      }
    }, 60000);
    setInterval(() => {
      if (state.profile && !document.hidden) {
        cloudFetch("/api/v1/account/me").then((me) => {
          if (me && me.wallet) {
            state.profile = me;
            const pill = document.getElementById("nc-cloud-pill");
            if (pill) {
              const name = firstName() || "Account";
              const plan = me.subscription?.plan_name || "Free";
              const tokens = Number(me.wallet?.available_total ?? 0).toLocaleString();
              pill.classList.add("online");
              pill.innerHTML = `<span class="nc-dot"></span><span>${esc(name)} · ${esc(plan)}</span><span class="nc-tokens">${tokens} tok</span>`;
            }
          }
        }).catch(() => {});
      }
    }, 10000);
    window.addEventListener("focus", () => {
      if (state.profile) {
        cloudFetch("/api/v1/account/me").then((me) => {
          if (me && me.wallet) {
            state.profile = me;
            renderUI();
          }
        }).catch(() => {});
      }
    });

    const obs = new MutationObserver(pruneRemovedUi);
    obs.observe(document.body, { childList: true, subtree: true });
    pruneRemovedUi();
  }

  function positionGreeting() {
    const greet = document.getElementById("nc-greeting");
    if (!greet || !state.profile) {
      if (greet) greet.hidden = true;
      return;
    }
    const editor = document.querySelector(
      'textarea[placeholder*="Ask"], [contenteditable="true"][role="textbox"], [data-component="prompt-input"], form textarea',
    );
    if (!editor) {
      greet.hidden = true;
      return;
    }
    const rect = editor.getBoundingClientRect();
    // Show ONLY on new/empty sessions (when the prompt box is centered vertically, not docked at bottom)
    const isNewSessionPrompt = rect.width > 160 && rect.top > 120 && rect.bottom < window.innerHeight - 130;
    if (!isNewSessionPrompt) {
      greet.hidden = true;
      return;
    }
    greet.style.left = `${Math.round(rect.left + rect.width / 2)}px`;
    greet.style.top = `${Math.max(56, Math.round(rect.top - 58))}px`;
    greet.hidden = false;
  }

  function pruneRemovedUi() {
    const blockedText = /^(pair device|pair a device|add server|connect to a server|use an api key instead|connect provider)$/i;
    for (const el of document.querySelectorAll("button, a, [role='menuitem'], [role='tab']")) {
      const t = (el.textContent || "").trim();
      if (blockedText.test(t) && !el.closest("#nc-modal-backdrop")) {
        el.style.display = "none";
      }
    }
  }

  function renderGreeting() {
    const greet = document.getElementById("nc-greeting");
    if (!greet) return;
    if (!state.profile) {
      greet.hidden = true;
      return;
    }
    greet.innerHTML = greetingText();
    greet.hidden = false;
    positionGreeting();
  }

  function renderUI() {
    const pill = document.getElementById("nc-cloud-pill");
    if (!pill) return;
    if (!state.profile) {
      pill.classList.remove("online");
      pill.innerHTML = `<span class="nc-dot"></span><span>Clerk Sign-In Required</span>`;
    } else {
      const name = firstName() || "Account";
      const plan = state.profile.subscription?.plan_name || "Free";
      const tokens = Number(state.profile.wallet?.available_total ?? 0).toLocaleString();
      pill.classList.add("online");
      pill.innerHTML = `<span class="nc-dot"></span><span>${esc(name)} · ${esc(plan)}</span><span class="nc-tokens">${tokens} tok</span>`;
    }
    renderGreeting();
    if (state.modalOpen || !state.profile) renderModal();
  }

  function setMsg(text, isErr = false) {
    const el = document.getElementById("nc-msg");
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("err", Boolean(isErr));
  }

  function renderModal() {
    const backdrop = document.getElementById("nc-modal-backdrop");
    if (!backdrop) return;
    const shouldShow = state.modalOpen || !state.profile;
    backdrop.hidden = !shouldShow;
    if (!shouldShow) return;

    if (!state.profile) {
      backdrop.innerHTML = `
        <div class="nc-modal">
          <div class="nc-modal-head">
            <div>
              <div class="nc-modal-title">Sign in to <span>NEURO Cloud</span></div>
              <div class="nc-modal-sub">One-click Clerk sign-in in your browser. NEURO unlocks automatically — no token pasting required. Your session stays signed in for 30 days.</div>
            </div>
          </div>
          <div class="nc-row">
            <button class="nc-btn gold" id="nc-open-clerk" type="button" style="width:100%;padding:11px 16px;font-size:13.5px">Sign in with Clerk (Browser)</button>
          </div>
          <details style="margin-top:4px;font-size:12px;color:rgba(244,244,248,0.6)">
            <summary style="cursor:pointer;user-select:none">Fallback: paste Clerk token manually</summary>
            <div style="margin-top:8px;display:flex;flex-direction:column;gap:8px">
              <textarea class="nc-input" id="nc-clerk-token" rows="3" placeholder="Paste the Clerk session token here…"></textarea>
              <button class="nc-btn primary" id="nc-verify-clerk" type="button">Unlock with Token</button>
            </div>
          </details>
          <div class="nc-msg" id="nc-msg"></div>
        </div>
      `;
      document.getElementById("nc-open-clerk").onclick = async () => {
        const btn = document.getElementById("nc-open-clerk");
        btn.disabled = true;
        setMsg("Opening secure Clerk sign-in in your browser…");
        try {
          if (window.neuro && typeof window.neuro.startClerkLogin === "function") {
            const res = await window.neuro.startClerkLogin();
            if (!res || !res.ok) throw new Error(res?.error || "Could not start local callback server.");
            setMsg("Waiting for Clerk sign-in in your browser… NEURO will unlock automatically.");
          } else {
            window.open(HOSTED_CLERK_URL, "_blank", "noopener");
            setMsg("Opened Clerk sign-in. Copy the token and paste it in the fallback box below.");
          }
        } catch (err) {
          setMsg(err.message || "Could not open browser login.", true);
        } finally {
          setTimeout(() => { btn.disabled = false; }, 1500);
        }
      };
      document.getElementById("nc-verify-clerk").onclick = async () => {
        const token = document.getElementById("nc-clerk-token").value.trim();
        if (!token) {
          setMsg("Paste your Clerk session token first.", true);
          return;
        }
        const btn = document.getElementById("nc-verify-clerk");
        btn.disabled = true;
        setMsg("Verifying Clerk session with Render backend…");
        try {
          await signInWithClerkToken(token);
          state.modalOpen = false;
          renderModal();
        } catch (err) {
          setMsg(err.message || "Clerk verification failed.", true);
        } finally {
          btn.disabled = false;
        }
      };
      return;
    }

    const u = state.profile.user || {};
    const sub = state.profile.subscription || {};
    const w = state.profile.wallet || {};
    const modelOpts = state.models
      .map(
        (m) =>
          `<option value="${esc(m.id)}" ${m.id === state.selectedModel ? "selected" : ""} ${m.accessible ? "" : "disabled"}>${esc(m.display_name)} (${esc(m.tier.toUpperCase())})${m.accessible ? "" : " — upgrade required"}</option>`,
      )
      .join("");

    backdrop.innerHTML = `
      <div class="nc-modal">
        <div class="nc-modal-head">
          <div>
            <div class="nc-modal-title">NEURO <span>Cloud</span></div>
            <div class="nc-modal-sub">Clerk verified: ${esc(u.full_name || "Account")} (${esc(u.email || "")})</div>
          </div>
          <button class="nc-btn ghost" id="nc-close" type="button">Close</button>
        </div>
        <div class="nc-stats">
          <div class="nc-stat"><label>Plan</label><b>${esc(sub.plan_name || "Free")}</b></div>
          <div class="nc-stat"><label>Sub Tokens</label><b>${Number(w.available_subscription ?? 0).toLocaleString()}</b></div>
          <div class="nc-stat"><label>Purchased</label><b>${Number(w.available_purchased ?? 0).toLocaleString()}</b></div>
        </div>
        <label class="nc-field">
          <span>Backend-Allocated Model (keys stay on Render)</span>
          <select class="nc-select" id="nc-model-select">${modelOpts || '<option value="">No models allocated</option>'}</select>
        </label>
        <label class="nc-field">
          <span>Quick NEURO Cloud Prompt (metered via Render)</span>
          <textarea class="nc-input" id="nc-cloud-prompt" rows="2" placeholder="Ask your allocated NEURO model…"></textarea>
        </label>
        <div class="nc-row">
          <button class="nc-btn primary" id="nc-cloud-send" type="button">Send via NEURO Cloud</button>
          <button class="nc-btn gold" id="nc-btn-integrations" type="button">Integrations</button>
          <button class="nc-btn" id="nc-btn-usage" type="button">Usage</button>
          <button class="nc-btn" id="nc-btn-catalog" type="button">Plans & Tokens</button>
          <button class="nc-btn" id="nc-btn-refresh" type="button">Refresh</button>
          <button class="nc-btn" id="nc-btn-logout" type="button">Sign out</button>
        </div>
        <div class="nc-int-list" id="nc-int-panel" hidden></div>
        <div class="nc-list" id="nc-detail" hidden></div>
        <div class="nc-msg" id="nc-msg"></div>
      </div>
    `;
    document.getElementById("nc-close").onclick = () => {
      state.modalOpen = false;
      backdrop.hidden = true;
    };
    document.getElementById("nc-model-select").onchange = (e) => {
      state.selectedModel = e.target.value;
      localStorage.setItem(STORAGE_MODEL, state.selectedModel);
    };
    const showList = (text) => {
      const box = document.getElementById("nc-detail");
      box.textContent = text;
      box.hidden = false;
    };
    const renderIntegrationsPanel = async () => {
      const panel = document.getElementById("nc-int-panel");
      if (!panel) return;
      panel.hidden = false;
      panel.innerHTML = `<div class="nc-int-meta">Loading connected platforms…</div>`;
      try {
        const res = await cloudFetch("/api/v1/integrations");
        const connectedMap = new Map((res.connected || []).map((c) => [c.provider, c]));
        const providers = res.providers || [];
        panel.innerHTML = providers
          .map((p) => {
            const c = connectedMap.get(p.provider);
            const status = c
              ? `${esc(c.account_label)} · ${esc(c.token_hint)}`
              : "Not connected";
            return `
              <div class="nc-int-card" data-provider="${esc(p.provider)}">
                <div class="nc-int-head">
                  <div class="nc-int-name">
                    <span class="nc-int-dot ${c ? "on" : ""}"></span>
                    <span>${esc(p.name)}</span>
                  </div>
                  <a class="nc-int-link" href="${esc(p.docs_url)}" target="_blank" rel="noopener">Get token ↗</a>
                </div>
                <div class="nc-int-meta">${status}</div>
                <div class="nc-int-actions">
                  <input class="nc-input" type="password" placeholder="${esc(p.token_label)}" data-tok-input="${esc(p.provider)}" />
                  <button class="nc-btn primary" type="button" data-connect="${esc(p.provider)}">${c ? "Update" : "Connect"}</button>
                  ${c ? `<button class="nc-btn" type="button" data-disconnect="${esc(p.provider)}">Remove</button>` : ""}
                </div>
                ${
                  c && p.provider === "github"
                    ? `<div class="nc-int-actions"><button class="nc-btn" type="button" data-gh-repos="1">List Repos</button></div>`
                    : c && p.provider !== "github"
                      ? `<div class="nc-int-actions"><button class="nc-btn" type="button" data-dep-list="${esc(p.provider)}">List Projects</button></div>`
                      : ""
                }
              </div>`;
          })
          .join("");
        panel.querySelectorAll("[data-connect]").forEach((btn) => {
          btn.onclick = async () => {
            const prov = btn.getAttribute("data-connect");
            const input = panel.querySelector(`[data-tok-input="${prov}"]`);
            const token = (input?.value || "").trim();
            if (!token) return setMsg(`Paste your ${prov} token first.`, true);
            btn.disabled = true;
            setMsg(`Verifying ${prov} token on Render backend…`);
            try {
              const r = await cloudFetch(`/api/v1/integrations/${encodeURIComponent(prov)}`, {
                method: "POST",
                body: { token },
              });
              input.value = "";
              setMsg(`${r.integration.name} connected as ${r.integration.account_label}.`);
              await renderIntegrationsPanel();
            } catch (err) {
              setMsg(err.message || `Failed to connect ${prov}.`, true);
            } finally {
              btn.disabled = false;
            }
          };
        });
        panel.querySelectorAll("[data-disconnect]").forEach((btn) => {
          btn.onclick = async () => {
            const prov = btn.getAttribute("data-disconnect");
            btn.disabled = true;
            try {
              await cloudFetch(`/api/v1/integrations/${encodeURIComponent(prov)}`, { method: "DELETE" });
              setMsg(`Disconnected ${prov}.`);
              await renderIntegrationsPanel();
            } catch (err) {
              setMsg(err.message || `Failed to disconnect ${prov}.`, true);
            } finally {
              btn.disabled = false;
            }
          };
        });
        const ghBtn = panel.querySelector("[data-gh-repos]");
        if (ghBtn) {
          ghBtn.onclick = async () => {
            try {
              const r = await cloudFetch("/api/v1/integrations/github/repos?limit=15");
              showList(
                `GitHub (${r.account}):\n` +
                  ((r.repos || []).map((x) => `• ${x.full_name} [${x.private ? "private" : "public"}] (${x.default_branch})`).join("\n") || "No repos found."),
              );
            } catch (err) {
              setMsg(err.message, true);
            }
          };
        }
        panel.querySelectorAll("[data-dep-list]").forEach((btn) => {
          btn.onclick = async () => {
            const prov = btn.getAttribute("data-dep-list");
            try {
              const r = await cloudFetch(`/api/v1/integrations/${encodeURIComponent(prov)}/projects`);
              showList(
                `${prov.toUpperCase()} (${r.account}):\n` +
                  ((r.projects || []).map((x) => `• ${x.name} (${x.id})${x.url ? " → " + x.url : ""}`).join("\n") || "No projects found."),
              );
            } catch (err) {
              setMsg(err.message, true);
            }
          };
        });
      } catch (err) {
        panel.innerHTML = `<div class="nc-msg err">${esc(err.message || "Could not load integrations.")}</div>`;
      }
    };
    document.getElementById("nc-btn-integrations").onclick = () => {
      const panel = document.getElementById("nc-int-panel");
      if (!panel.hidden) {
        panel.hidden = true;
        return;
      }
      renderIntegrationsPanel();
    };
    document.getElementById("nc-cloud-send").onclick = async () => {
      const prompt = document.getElementById("nc-cloud-prompt").value.trim();
      if (!prompt) return setMsg("Enter a prompt first.", true);
      const btn = document.getElementById("nc-cloud-send");
      btn.disabled = true;
      setMsg("Sending to Render AI Gateway…");
      try {
        const res = await cloudFetch("/api/v1/ai/chat/completions", {
          method: "POST",
          body: {
            model: state.selectedModel || undefined,
            messages: [{ role: "user", content: prompt }],
            stream: false,
            max_tokens: 1024,
          },
        });
        const reply = res?.choices?.[0]?.message?.content || "(empty response)";
        const charged = res?.neuro?.tokens_charged ?? 0;
        showList(`${reply}\n\n[NEURO Cloud charged ${charged} tokens]`);
        await loadAccountAndModels();
        setMsg(`Completed · ${charged} tokens charged.`);
      } catch (err) {
        if (err.status === 401) clearSession();
        else setMsg(err.message || "Request failed.", true);
      } finally {
        btn.disabled = false;
      }
    };
    document.getElementById("nc-btn-usage").onclick = async () => {
      try {
        const res = await cloudFetch("/api/v1/account/usage?limit=15");
        showList((res.items || []).map((r) => `${r.model_id} · ${r.neuro_tokens_charged} tok · ${r.status} · ${r.latency_ms}ms`).join("\n") || "No cloud usage yet.");
      } catch (err) { setMsg(err.message, true); }
    };
    document.getElementById("nc-btn-catalog").onclick = async () => {
      try {
        const cat = await rawFetch("/api/v1/billing/catalog");
        const lines = [
          `Billing mode: ${String(cat.mode || "test").toUpperCase()}`,
          "--- Plans ---",
          ...(cat.plans || []).map((p) => `${p.name}: ₹${(p.price_inr_paise / 100).toFixed(0)}/mo · ${Number(p.monthly_token_allowance).toLocaleString()} tok`),
          "--- Token Packs ---",
          ...(cat.token_packs || []).map((pk) => `${pk.name}: ₹${(pk.price_inr_paise / 100).toFixed(0)} · ${Number(pk.tokens).toLocaleString()} tok`),
        ];
        showList(lines.join("\n"));
      } catch (err) { setMsg(err.message, true); }
    };
    document.getElementById("nc-btn-refresh").onclick = async () => {
      try {
        await loadAccountAndModels();
        setMsg("Account & allocated models refreshed.");
      } catch (err) {
        if (err.status === 401) clearSession();
        else setMsg(err.message, true);
      }
    };
    document.getElementById("nc-btn-logout").onclick = async () => {
      const rt = state.refreshToken || localStorage.getItem(STORAGE_REFRESH_TOKEN) || "";
      await cloudFetch("/api/v1/auth/logout", { method: "POST", body: { refresh_token: rt || null } }).catch(() => {});
      clearSession();
    };
  }

  async function init() {
    buildUI();
    if (window.neuro && typeof window.neuro.onClerkToken === "function") {
      window.neuro.onClerkToken(async (tok) => {
        if (!tok) return;
        setMsg("Completing Clerk sign-in automatically…");
        try {
          await signInWithClerkToken(String(tok).trim());
          state.modalOpen = false;
          renderModal();
        } catch (err) {
          setMsg(err.message || "Automatic Clerk verification failed.", true);
        }
      });
    }
    setLocked(true);
    state.modalOpen = true;
    renderUI();
    if (state.refreshToken) {
      try {
        await ensureAccessToken(true);
        await loadAccountAndModels();
        state.modalOpen = false;
        renderModal();
      } catch {
        clearSession();
      }
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
