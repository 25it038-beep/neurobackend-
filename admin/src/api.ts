const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

let accessToken = sessionStorage.getItem("neuro_admin_access") || "";
let refreshToken = sessionStorage.getItem("neuro_admin_refresh") || "";

export function setTokens(access: string, refresh: string) {
  accessToken = access;
  refreshToken = refresh;
  if (access) sessionStorage.setItem("neuro_admin_access", access);
  else sessionStorage.removeItem("neuro_admin_access");
  if (refresh) sessionStorage.setItem("neuro_admin_refresh", refresh);
  else sessionStorage.removeItem("neuro_admin_refresh");
}

export function clearTokens() {
  setTokens("", "");
}

export function hasSession() {
  return Boolean(accessToken || refreshToken);
}

async function rawFetch(path: string, init: RequestInit = {}, token = "") {
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...(init.headers as Record<string, string>),
  };
  if (init.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (token) headers.Authorization = `Bearer ${token}`;
  const resp = await fetch(`${API_BASE}${path}`, { ...init, headers });
  const text = await resp.text();
  const data = text ? JSON.parse(text) : null;
  if (!resp.ok) {
    const msg = data?.error?.message || data?.detail || `HTTP ${resp.status}`;
    const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg)) as Error & { status?: number };
    err.status = resp.status;
    throw err;
  }
  return data;
}

async function tryRefresh(): Promise<boolean> {
  if (!refreshToken) return false;
  try {
    const data = await rawFetch("/api/v1/auth/refresh", {
      method: "POST",
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    setTokens(data.access_token, data.refresh_token);
    return true;
  } catch {
    clearTokens();
    return false;
  }
}

export async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  try {
    return (await rawFetch(path, init, accessToken)) as T;
  } catch (err) {
    const status = (err as { status?: number }).status;
    if (status === 401 && (await tryRefresh())) {
      return (await rawFetch(path, init, accessToken)) as T;
    }
    throw err;
  }
}

export async function loginAdmin(email: string, password: string) {
  const data = await rawFetch("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
  if (!["admin", "superadmin"].includes(data.user?.role)) {
    throw new Error("This account does not have administrative privileges.");
  }
  setTokens(data.access_token, data.refresh_token);
  return data.user;
}

export async function logoutAdmin() {
  if (accessToken) {
    await rawFetch(
      "/api/v1/auth/logout",
      { method: "POST", body: JSON.stringify({ refresh_token: refreshToken || null }) },
      accessToken,
    ).catch(() => {});
  }
  clearTokens();
}
