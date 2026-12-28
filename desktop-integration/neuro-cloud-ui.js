"use strict";

/* NEURO Cloud Account, Billing, Devices & Signed Updates UI (renderer).
 * Uses strictly allowlisted window.neuro IPC channels — zero direct network calls.
 */

function cloudMsg(text, isErr = false) {
  const el = $("cloudMsg");
  if (!el) return;
  el.textContent = String(text || "");
  el.classList.toggle("err", Boolean(isErr));
  el.hidden = !text;
}

function fmtNum(n) {
  return Number(n || 0).toLocaleString();
}

function fillCloudSettings() {
  const c = S.settings?.cloud || {};
  if ($("cloudBaseUrlInput")) $("cloudBaseUrlInput").value = c.baseUrl || "http://127.0.0.1:8000";
  if ($("cloudUpdateChannel")) $("cloudUpdateChannel").value = c.updateChannel === "beta" ? "beta" : "stable";
  if ($("cloudAutoUpdates")) $("cloudAutoUpdates").checked = c.autoCheckUpdates !== false;
  renderCloudStatus(S.runtime?.cloud || {});
  renderUpdateStatus(S.runtime?.updater || {});
}

function renderCloudStatus(st) {
  const signedIn = Boolean(st?.signedIn);
  const authForm = $("cloudAuthForm");
  const profileBox = $("cloudProfileBox");
  const chip = $("cloudPlanChip");
  if (authForm) authForm.hidden = signedIn;
  if (profileBox) profileBox.hidden = !signedIn;
  if (!signedIn) {
    if (chip) chip.textContent = "Signed out";
    return;
  }
  const user = st.user || {};
  const sub = st.subscription || {};
  const wallet = st.wallet || {};
  if (chip) chip.textContent = (sub.plan_name || "Free") + " · " + fmtNum(wallet.available_total) + " tok";
  if ($("cloudProfileLine")) {
    $("cloudProfileLine").textContent = `${user.full_name || "Account"} (${user.email || ""})`;
  }
  if ($("cloudPlanName")) $("cloudPlanName").textContent = sub.plan_name || "Free";
  if ($("cloudSubTokens")) $("cloudSubTokens").textContent = fmtNum(wallet.available_subscription ?? wallet.subscription_balance);
  if ($("cloudPurTokens")) $("cloudPurTokens").textContent = fmtNum(wallet.available_purchased ?? wallet.purchased_balance);
}

function renderUpdateStatus(u) {
  const statusEl = $("cloudUpdateStatus");
  const btnDl = $("btnCloudDownloadUpdate");
  const btnInst = $("btnCloudInstallUpdate");
  if (statusEl && u?.message) statusEl.textContent = u.message;
  if (btnDl) btnDl.hidden = u?.status !== "available";
  if (btnInst) btnInst.hidden = u?.status !== "ready";
}

async function refreshCloudAccount() {
  try {
    const me = await api.invoke("cloud-me");
    renderCloudStatus({ signedIn: true, ...me });
    const modelsRes = await api.invoke("cloud-models").catch(() => ({ models: [] }));
    const sel = $("cloudModelSelect");
    if (sel) {
      sel.textContent = "";
      const selected = S.settings?.cloud?.selectedModel || "";
      for (const m of modelsRes.models || []) {
        const opt = h("option", {
          value: m.id,
          text: `${m.display_name} (${m.tier.toUpperCase()})${m.accessible ? "" : " — upgrade required"}`,
        });
        if (!m.accessible) opt.disabled = true;
        if (m.id === selected) opt.selected = true;
        sel.append(opt);
      }
      if (!sel.options.length) sel.append(h("option", { value: "", text: "No cloud models enabled" }));
    }
  } catch (err) {
    cloudMsg(err?.message || "Could not refresh cloud account.", true);
  }
}

function bindCloudUi() {
  if (!$("cloudAccountCard")) return;

  api.on("neuro:cloud-status", (st) => {
    if (!S.runtime) S.runtime = {};
    S.runtime.cloud = st;
    renderCloudStatus(st);
    if (typeof updateChatStatus === "function") updateChatStatus();
  });
  api.on("neuro:update-status", (u) => {
    if (!S.runtime) S.runtime = {};
    S.runtime.updater = u;
    renderUpdateStatus(u);
  });

  $("btnCloudSaveUrl")?.addEventListener("click", async () => {
    const baseUrl = $("cloudBaseUrlInput").value.trim();
    const res = await savePatch({ cloud: { baseUrl } });
    if (res?.settings) {
      applySettings(res.settings, { fill: true });
      cloudMsg("Cloud API URL updated.");
    }
  });

  $("btnCloudLogin")?.addEventListener("click", async () => {
    cloudMsg("Signing in…");
    try {
      const res = await api.invoke("cloud-login", {
        email: $("cloudEmailInput").value.trim(),
        password: $("cloudPasswordInput").value,
      });
      $("cloudPasswordInput").value = "";
      renderCloudStatus(res.status);
      await refreshCloudAccount();
      cloudMsg("Signed in to NEURO Cloud.");
    } catch (err) {
      cloudMsg(err?.message || "Sign in failed.", true);
    }
  });

  $("btnCloudRegister")?.addEventListener("click", async () => {
    cloudMsg("Creating account…");
    try {
      const res = await api.invoke("cloud-register", {
        email: $("cloudEmailInput").value.trim(),
        password: $("cloudPasswordInput").value,
        fullName: $("cloudNameInput").value.trim(),
      });
      $("cloudPasswordInput").value = "";
      renderCloudStatus(res.status);
      await refreshCloudAccount();
      cloudMsg("Account created! Free monthly tokens granted.");
    } catch (err) {
      cloudMsg(err?.message || "Registration failed.", true);
    }
  });

  $("btnCloudLogout")?.addEventListener("click", async () => {
    await api.invoke("cloud-logout", { revokeAll: false }).catch(() => {});
    renderCloudStatus({ signedIn: false });
    if ($("cloudDetailOut")) $("cloudDetailOut").textContent = "";
    cloudMsg("Signed out.");
  });

  $("btnCloudRefresh")?.addEventListener("click", refreshCloudAccount);

  $("cloudModelSelect")?.addEventListener("change", async () => {
    const model = $("cloudModelSelect").value;
    if (!model) return;
    await savePatch({ cloud: { selectedModel: model } });
    cloudMsg(`Cloud model set to ${model}.`);
  });

  $("btnCloudUsage")?.addEventListener("click", async () => {
    try {
      const res = await api.invoke("cloud-usage", { limit: 10 });
      const lines = (res?.items || []).map(
        (r) => `${r.model_id} · ${r.neuro_tokens_charged} tok · ${r.status} · ${r.latency_ms}ms`,
      );
      $("cloudDetailOut").textContent = lines.length ? lines.join("\n") : "No cloud AI usage yet.";
    } catch (err) {
      cloudMsg(err?.message || "Could not load usage.", true);
    }
  });

  $("btnCloudDevices")?.addEventListener("click", async () => {
    try {
      const res = await api.invoke("cloud-devices");
      const lines = (res?.items || []).map(
        (d) => `${d.name} (${d.platform}/${d.arch} v${d.app_version})${d.is_current ? " [This PC]" : ""}${d.revoked ? " [Revoked]" : ""}`,
      );
      $("cloudDetailOut").textContent = lines.length ? lines.join("\n") : "No registered devices.";
    } catch (err) {
      cloudMsg(err?.message || "Could not load devices.", true);
    }
  });

  const openBillingCatalog = async (kind) => {
    try {
      const cat = await api.invoke("cloud-catalog");
      const list = kind === "subscription" ? cat.plans : cat.token_packs;
      const lines = (list || []).map((item) => {
        const price = `₹${(item.price_inr_paise / 100).toFixed(0)}`;
        const qty = kind === "subscription" ? fmtNum(item.monthly_token_allowance) + " tok/mo" : fmtNum(item.tokens) + " tok";
        return `${item.name} (${item.code}) — ${price} · ${qty}`;
      });
      $("cloudDetailOut").textContent =
        `Billing mode: ${(cat.mode || "test").toUpperCase()}\n` +
        (lines.join("\n") || "No items available.");
      if (!cat.razorpay_configured) {
        cloudMsg("Razorpay Test Mode keys are not configured on the server yet.", true);
      }
    } catch (err) {
      cloudMsg(err?.message || "Could not load billing catalog.", true);
    }
  };
  $("btnCloudUpgrade")?.addEventListener("click", () => openBillingCatalog("subscription"));
  $("btnCloudBuyTokens")?.addEventListener("click", () => openBillingCatalog("token_pack"));

  $("cloudUpdateChannel")?.addEventListener("change", () => {
    savePatch({ cloud: { updateChannel: $("cloudUpdateChannel").value } });
  });
  $("cloudAutoUpdates")?.addEventListener("change", () => {
    savePatch({ cloud: { autoCheckUpdates: $("cloudAutoUpdates").checked } });
  });
  $("btnCloudCheckUpdate")?.addEventListener("click", async () => {
    const channel = $("cloudUpdateChannel")?.value || "stable";
    const st = await api.invoke("cloud-update-check", { channel });
    renderUpdateStatus(st);
  });
  $("btnCloudDownloadUpdate")?.addEventListener("click", async () => {
    try {
      const st = await api.invoke("cloud-update-download");
      renderUpdateStatus(st);
    } catch (err) {
      cloudMsg(err?.message || "Update download failed.", true);
    }
  });
  $("btnCloudInstallUpdate")?.addEventListener("click", async () => {
    try {
      await api.invoke("cloud-update-install");
      cloudMsg("Backup saved and installer launched.");
    } catch (err) {
      cloudMsg(err?.message || "Update install failed.", true);
    }
  });
  $("btnCloudRollbackUpdate")?.addEventListener("click", async () => {
    try {
      const res = await api.invoke("cloud-update-rollback");
      cloudMsg(`Restored backup v${res.restoredVersion}. Restart NEURO to apply.`);
    } catch (err) {
      cloudMsg(err?.message || "Rollback failed.", true);
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  try {
    bindCloudUi();
  } catch {
    /* ignore */
  }
});
