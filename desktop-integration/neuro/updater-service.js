// NEURO Desktop Secure Update Service
// Uses NEURO Cloud versioned release manifests (stable & beta channels).
// Verifies:
//   1. SHA-256 checksum of downloaded installer
//   2. Windows Authenticode digital signature (and optional thumbprint pin)
//   3. Backup of current app files before launch, with rollback support
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");
const { execFile } = require("node:child_process");

function verifyAuthenticode(filePath, expectedThumbprint = "") {
  return new Promise((resolve) => {
    if (process.platform !== "win32") {
      resolve({ ok: true, skipped: true, status: "NonWindows" });
      return;
    }
    const escaped = filePath.replace(/'/g, "''");
    const cmd = `$sig = Get-AuthenticodeSignature -LiteralPath '${escaped}'; [pscustomobject]@{ Status = [string]$sig.Status; Thumbprint = [string]$sig.SignerCertificate.Thumbprint; Subject = [string]$sig.SignerCertificate.Subject } | ConvertTo-Json -Compress`;
    execFile("powershell.exe", ["-NoProfile", "-Command", cmd], { windowsHide: true, timeout: 15000 }, (err, stdout) => {
      if (err) {
        resolve({ ok: false, status: "Error", error: err.message });
        return;
      }
      try {
        const parsed = JSON.parse(String(stdout || "").trim());
        const statusOk = parsed.Status === "Valid";
        const thumbOk =
          !expectedThumbprint ||
          String(parsed.Thumbprint || "").toUpperCase() === String(expectedThumbprint).trim().toUpperCase();
        resolve({
          ok: statusOk && thumbOk,
          status: parsed.Status,
          thumbprint: parsed.Thumbprint || "",
          subject: parsed.Subject || "",
          error: !statusOk
            ? `Authenticode signature status is '${parsed.Status}'.`
            : !thumbOk
              ? "Signer certificate thumbprint does not match the release manifest."
              : "",
        });
      } catch {
        resolve({ ok: false, status: "ParseError", error: "Could not read Authenticode signature." });
      }
    });
  });
}

function sha256File(filePath) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha256");
    const stream = fs.createReadStream(filePath);
    stream.on("data", (chunk) => hash.update(chunk));
    stream.on("error", reject);
    stream.on("end", () => resolve(hash.digest("hex")));
  });
}

class NeuroUpdater {
  constructor({ cloudClient, appDir, userDataPath, currentVersion = "2.0.0", onStatus = () => {} }) {
    this.cloudClient = cloudClient;
    this.appDir = appDir;
    this.userDataPath = userDataPath;
    this.currentVersion = currentVersion;
    this.onStatus = onStatus;
    this.latestManifest = null;
    this.downloadedPath = "";
    this.state = { status: "idle", progress: 0, message: "", manifest: null };
  }

  _setState(patch) {
    this.state = { ...this.state, ...patch };
    this.onStatus(this.state);
    return this.state;
  }

  async check({ channel = "stable" } = {}) {
    this._setState({ status: "checking", message: "Checking NEURO Cloud for updates…" });
    try {
      const manifest = await this.cloudClient.checkUpdate({ channel });
      if (!manifest?.update_available) {
        this.latestManifest = null;
        return this._setState({
          status: "up_to_date",
          progress: 0,
          message: `You are running the latest version (${this.currentVersion}).`,
          manifest: null,
        });
      }
      this.latestManifest = manifest;
      return this._setState({
        status: "available",
        progress: 0,
        message: manifest.mandatory
          ? `Mandatory update v${manifest.latest_version} available.`
          : `Update v${manifest.latest_version} available.`,
        manifest,
      });
    } catch (err) {
      return this._setState({
        status: "error",
        message: err?.message || "Could not check for updates.",
      });
    }
  }

  async download(manifest = this.latestManifest) {
    if (!manifest?.download_url || !manifest?.sha256) {
      throw new Error("No valid update manifest is available.");
    }
    if (!/^https:\/\//i.test(manifest.download_url) && !/^http:\/\/(localhost|127\.0\.0\.1)/i.test(manifest.download_url)) {
      throw new Error("Update download URL must use HTTPS.");
    }
    const dir = path.join(os.tmpdir(), "neuro-updates");
    fs.mkdirSync(dir, { recursive: true });
    const safeName = path.basename(manifest.file_name || `NEURO-Setup-${manifest.latest_version}.exe`);
    const target = path.join(dir, safeName);

    this._setState({ status: "downloading", progress: 0, message: `Downloading ${safeName}…` });
    const resp = await fetch(manifest.download_url, { signal: AbortSignal.timeout(300000) });
    if (!resp.ok || !resp.body) throw new Error(`Download failed (HTTP ${resp.status}).`);

    const total = Number(resp.headers.get("content-length") || manifest.file_size || 0);
    const reader = resp.body.getReader();
    const out = fs.createWriteStream(target);
    let received = 0;

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        out.write(Buffer.from(value));
        received += value.byteLength;
        if (total > 0) {
          const pct = Math.min(100, Math.round((received / total) * 100));
          this._setState({ status: "downloading", progress: pct, message: `Downloading ${safeName} (${pct}%)…` });
        }
      }
      await new Promise((resolve, reject) => {
        out.end(() => resolve());
        out.on("error", reject);
      });
    } catch (err) {
      out.destroy();
      try { fs.unlinkSync(target); } catch {}
      this._setState({ status: "error", message: err?.message || "Download failed." });
      throw err;
    }

    this._setState({ status: "verifying", progress: 100, message: "Verifying SHA-256 checksum…" });
    const actualSha = await sha256File(target);
    if (actualSha.toLowerCase() !== String(manifest.sha256).toLowerCase()) {
      try { fs.unlinkSync(target); } catch {}
      const msg = "SHA-256 checksum mismatch. Downloaded installer was discarded.";
      this._setState({ status: "error", message: msg });
      throw new Error(msg);
    }

    if (manifest.authenticode_signed) {
      this._setState({ status: "verifying", progress: 100, message: "Verifying Windows Authenticode signature…" });
      const sig = await verifyAuthenticode(target, manifest.authenticode_thumbprint || "");
      if (!sig.ok) {
        try { fs.unlinkSync(target); } catch {}
        const msg = sig.error || "Authenticode verification failed.";
        this._setState({ status: "error", message: msg });
        throw new Error(msg);
      }
    }

    this.downloadedPath = target;
    return this._setState({
      status: "ready",
      progress: 100,
      message: `Update v${manifest.latest_version} verified and ready to install.`,
      manifest,
      filePath: target,
    });
  }

  createBackup() {
    const backupRoot = path.join(this.userDataPath, "update-backups");
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    const dest = path.join(backupRoot, `v${this.currentVersion}-${stamp}`);
    fs.mkdirSync(dest, { recursive: true });
    if (this.appDir && fs.existsSync(this.appDir)) {
      fs.cpSync(this.appDir, path.join(dest, "app"), { recursive: true, force: true });
    }
    const marker = { version: this.currentVersion, createdAt: Date.now(), path: dest };
    fs.writeFileSync(path.join(backupRoot, "latest.json"), JSON.stringify(marker, null, 2));
    return marker;
  }

  rollbackLastBackup() {
    const backupRoot = path.join(this.userDataPath, "update-backups");
    const markerPath = path.join(backupRoot, "latest.json");
    if (!fs.existsSync(markerPath)) {
      throw new Error("No previous update backup found.");
    }
    const marker = JSON.parse(fs.readFileSync(markerPath, "utf8"));
    const savedApp = path.join(marker.path, "app");
    if (!fs.existsSync(savedApp)) {
      throw new Error("Backup directory is incomplete or missing.");
    }
    fs.cpSync(savedApp, this.appDir, { recursive: true, force: true });
    return { ok: true, restoredVersion: marker.version };
  }

  async install(shell) {
    if (!this.downloadedPath || !fs.existsSync(this.downloadedPath)) {
      throw new Error("No verified installer is ready. Download the update first.");
    }
    this.createBackup();
    const errText = await shell.openPath(this.downloadedPath);
    if (errText) throw new Error(`Could not launch installer: ${errText}`);
    return { ok: true, launched: this.downloadedPath };
  }
}

module.exports = { NeuroUpdater, verifyAuthenticode, sha256File };
