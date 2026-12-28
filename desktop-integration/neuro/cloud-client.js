// NEURO Cloud SaaS Client (Electron Main Process Only)
// Handles authentication, rotating refresh tokens (encrypted with Windows DPAPI),
// device registration, billing, usage/ledger queries, and authenticated AI streaming.
// NEVER embeds provider secrets or payment secrets.
const os = require("node:os");
const crypto = require("node:crypto");
const { AiError, streamCompletion, detectCapabilities } = require("./nvidia");

function normalizeCloudUrl(value) {
  const raw = String(value || "").trim().replace(/\/+$/, "");
  if (!raw) return "http://127.0.0.1:8000";
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error("Enter a valid NEURO Cloud URL (e.g. https://api.neuro.hsaisolutions.com).");
  }
  const isLocal = ["localhost", "127.0.0.1", "[::1]"].includes(parsed.hostname);
  if (parsed.protocol !== "https:" && !(parsed.protocol === "http:" && isLocal)) {
    throw new Error("NEURO Cloud URL must use HTTPS (HTTP is allowed only on localhost).");
  }
  if (parsed.username || parsed.password) {
    throw new Error("NEURO Cloud URL cannot include embedded credentials.");
  }
  return parsed.origin + parsed.pathname.replace(/\/+$/, "");
}

function computeDeviceFingerprint(salt = "") {
  const material = [
    os.hostname(),
    process.platform,
    process.arch,
    os.userInfo().username || "user",
    salt || "neuro-desktop-v2",
  ].join("|");
  return crypto.createHash("sha256").update(material).digest("hex");
}

class CloudAiClient {
  constructor({ cloudClient, model, capabilities } = {}) {
    this.cloudClient = cloudClient;
    this.model = model || "";
    this.capabilities = capabilities || detectCapabilities(this.model);
  }

  async complete(messages, options = {}) {
    const {
      tools,
      signal,
      onDelta,
      onReasoning,
      temperature = 0.4,
      maxTokens = 1200,
      capabilities = this.capabilities,
    } = options;
    const token = await this.cloudClient.ensureAccessToken();
    const url = this.cloudClient.getBaseUrl() + "/api/v1/ai/chat/completions";
    const allowTools = Boolean(capabilities?.tools && Array.isArray(tools) && tools.length);
    try {
      return await streamCompletion({
        url,
        key: token,
        model: this.model,
        messages,
        tools: allowTools ? tools : undefined,
        temperature,
        maxTokens,
        signal,
        onDelta,
        onReasoning,
        isLocal: false,
      });
    } catch (error) {
      if (error?.status === 401) {
        // Attempt a single transparent refresh and retry
        const refreshed = await this.cloudClient.ensureAccessToken({ forceRefresh: true });
        return await streamCompletion({
          url,
          key: refreshed,
          model: this.model,
          messages,
          tools: allowTools ? tools : undefined,
          temperature,
          maxTokens,
          signal,
          onDelta,
          onReasoning,
          isLocal: false,
        });
      }
      if (error?.status === 402) {
        throw new AiError(
          "Your NEURO Cloud token balance is too low. Top up tokens or upgrade your plan in Settings → NEURO Cloud.",
          { code: "insufficient_tokens", status: 402 },
        );
      }
      if (error?.status === 403) {
        throw new AiError(
          "This model requires a higher NEURO Cloud plan. Select a supported model or upgrade in Settings → NEURO Cloud.",
          { code: "plan_upgrade_required", status: 403 },
        );
      }
      throw error;
    }
  }
}

class NeuroCloudClient {
  constructor({ safeStorage, getPrefs, savePrefs, appVersion = "2.0.0", onStatus = () => {} }) {
    this.safeStorage = safeStorage;
    this.getPrefs = getPrefs;
    this.savePrefs = savePrefs;
    this.appVersion = appVersion;
    this.onStatus = onStatus;
    this.accessToken = "";
    this.accessExpiresAt = 0;
    this.profile = null;
    this.refreshPromise = null;
  }

  getBaseUrl() {
    const prefs = this.getPrefs();
    try {
      return normalizeCloudUrl(prefs?.cloud?.baseUrl || "http://127.0.0.1:8000");
    } catch {
      return "http://127.0.0.1:8000";
    }
  }

  _canEncrypt() {
    try {
      return Boolean(this.safeStorage && this.safeStorage.isEncryptionAvailable());
    } catch {
      return false;
    }
  }

  _readRefreshToken() {
    const enc = this.getPrefs()?.cloud?.refreshEncrypted || "";
    if (!enc || !this._canEncrypt()) return "";
    try {
      return this.safeStorage.decryptString(Buffer.from(enc, "base64"));
    } catch {
      return "";
    }
  }

  _writeRefreshToken(rawToken) {
    const prefs = this.getPrefs();
    if (!prefs?.cloud) return;
    if (!rawToken) {
      prefs.cloud.refreshEncrypted = "";
    } else if (this._canEncrypt()) {
      prefs.cloud.refreshEncrypted = this.safeStorage.encryptString(rawToken).toString("base64");
    }
    this.savePrefs();
  }

  _devicePayload() {
    const prefs = this.getPrefs();
    const name = prefs?.cloud?.deviceName || `${os.hostname()} (NEURO)`;
    return {
      fingerprint: computeDeviceFingerprint(prefs?.cloud?.deviceSalt || ""),
      name: String(name).slice(0, 120),
      platform: process.platform,
      arch: process.arch,
      app_version: this.appVersion,
    };
  }

  _applyTokens(data) {
    if (data?.access_token) {
      this.accessToken = data.access_token;
      const ttl = Math.max(60, Number(data.expires_in) || 900);
      this.accessExpiresAt = Date.now() + (ttl - 30) * 1000;
    }
    if (data?.refresh_token) {
      this._writeRefreshToken(data.refresh_token);
    }
    if (data?.user) {
      this.profile = {
        ...(this.profile || {}),
        user: data.user,
        wallet: data.user.wallet || this.profile?.wallet || null,
      };
    }
    this.onStatus(this.getStatus());
  }

  clearSession() {
    this.accessToken = "";
    this.accessExpiresAt = 0;
    this.profile = null;
    this._writeRefreshToken("");
    this.onStatus(this.getStatus());
  }

  getStatus() {
    const hasRefresh = Boolean(this._readRefreshToken());
    return {
      baseUrl: this.getBaseUrl(),
      signedIn: Boolean(this.accessToken || hasRefresh),
      authenticated: Boolean(this.accessToken && Date.now() < this.accessExpiresAt),
      user: this.profile?.user || null,
      subscription: this.profile?.subscription || null,
      wallet: this.profile?.wallet || null,
      currentDeviceId: this.profile?.current_device_id || null,
    };
  }

  async _rawFetch(path, { method = "GET", body, token = "", timeoutMs = 15000 } = {}) {
    const url = this.getBaseUrl() + path;
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (token) headers.Authorization = "Bearer " + token;
    const resp = await fetch(url, {
      method,
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(timeoutMs),
    });
    const text = await resp.text();
    let json = null;
    try {
      json = text ? JSON.parse(text) : null;
    } catch {
      json = null;
    }
    if (!resp.ok) {
      const msg = json?.error?.message || json?.detail || `Request failed (HTTP ${resp.status})`;
      const code = json?.error?.code || "http_error";
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = resp.status;
      err.code = code;
      throw err;
    }
    return json;
  }

  async ensureAccessToken({ forceRefresh = false } = {}) {
    if (!forceRefresh && this.accessToken && Date.now() < this.accessExpiresAt) {
      return this.accessToken;
    }
    if (this.refreshPromise) return this.refreshPromise;
    const refreshToken = this._readRefreshToken();
    if (!refreshToken) {
      throw new AiError("Sign in to your NEURO Cloud account in Settings to use cloud AI.", {
        code: "cloud_auth_required",
        status: 401,
      });
    }
    this.refreshPromise = (async () => {
      try {
        const data = await this._rawFetch("/api/v1/auth/refresh", {
          method: "POST",
          body: { refresh_token: refreshToken },
        });
        this._applyTokens(data);
        return this.accessToken;
      } catch (err) {
        if (err.status === 401 || err.status === 403) {
          this.clearSession();
        }
        throw err;
      } finally {
        this.refreshPromise = null;
      }
    })();
    return this.refreshPromise;
  }

  async request(path, options = {}) {
    const token = await this.ensureAccessToken();
    try {
      return await this._rawFetch(path, { ...options, token });
    } catch (err) {
      if (err.status === 401) {
        const refreshed = await this.ensureAccessToken({ forceRefresh: true });
        return await this._rawFetch(path, { ...options, token: refreshed });
      }
      throw err;
    }
  }

  async register({ email, password, fullName }) {
    const data = await this._rawFetch("/api/v1/auth/register", {
      method: "POST",
      body: {
        email: String(email || "").trim(),
        password: String(password || ""),
        full_name: String(fullName || "").trim(),
        device: this._devicePayload(),
      },
    });
    this._applyTokens(data);
    await this.getMe().catch(() => null);
    return this.getStatus();
  }

  async login({ email, password }) {
    const data = await this._rawFetch("/api/v1/auth/login", {
      method: "POST",
      body: {
        email: String(email || "").trim(),
        password: String(password || ""),
        device: this._devicePayload(),
      },
    });
    this._applyTokens(data);
    await this.getMe().catch(() => null);
    return this.getStatus();
  }

  async logout({ revokeAll = false } = {}) {
    const refreshToken = this._readRefreshToken();
    try {
      if (this.accessToken) {
        await this._rawFetch("/api/v1/auth/logout", {
          method: "POST",
          token: this.accessToken,
          body: { refresh_token: refreshToken || null, revoke_all: Boolean(revokeAll) },
        });
      }
    } catch {
      /* always clear local session */
    }
    this.clearSession();
    return this.getStatus();
  }

  async getMe() {
    const data = await this.request("/api/v1/account/me");
    this.profile = data;
    this.onStatus(this.getStatus());
    return data;
  }

  async getLedger(limit = 30) {
    return this.request(`/api/v1/account/ledger?limit=${Math.min(200, Math.max(1, limit))}`);
  }

  async getUsage(limit = 30) {
    return this.request(`/api/v1/account/usage?limit=${Math.min(200, Math.max(1, limit))}`);
  }

  async listDevices() {
    return this.request("/api/v1/account/devices");
  }

  async revokeDevice(deviceId) {
    return this.request(`/api/v1/account/devices/${encodeURIComponent(deviceId)}`, { method: "DELETE" });
  }

  async listModels() {
    const data = await this.request("/api/v1/ai/models");
    return data?.data || [];
  }

  async getCatalog() {
    return this._rawFetch("/api/v1/billing/catalog");
  }

  async createOrder({ kind, code }) {
    return this.request("/api/v1/billing/orders", {
      method: "POST",
      body: { kind, code },
    });
  }

  async verifyPayment({ razorpay_order_id, razorpay_payment_id, razorpay_signature }) {
    const res = await this.request("/api/v1/billing/verify", {
      method: "POST",
      body: { razorpay_order_id, razorpay_payment_id, razorpay_signature },
    });
    await this.getMe().catch(() => null);
    return res;
  }

  async listPayments(limit = 30) {
    return this.request(`/api/v1/billing/payments?limit=${Math.min(200, Math.max(1, limit))}`);
  }

  async checkUpdate({ channel = "stable" } = {}) {
    const qs = new URLSearchParams({
      version: this.appVersion,
      channel: channel === "beta" ? "beta" : "stable",
      platform: process.platform === "win32" ? "win32" : "win32",
      arch: process.arch === "arm64" ? "arm64" : "x64",
    });
    return this._rawFetch(`/api/v1/updates/check?${qs.toString()}`);
  }

  createAiClient(model) {
    return new CloudAiClient({
      cloudClient: this,
      model,
      capabilities: detectCapabilities(model),
    });
  }
}

module.exports = {
  NeuroCloudClient,
  CloudAiClient,
  normalizeCloudUrl,
  computeDeviceFingerprint,
};
