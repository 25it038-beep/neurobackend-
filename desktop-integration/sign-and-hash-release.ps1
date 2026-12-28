<#
.SYNOPSIS
  Signs a NEURO Windows installer with Authenticode (optional if cert supplied),
  verifies the signature, computes SHA-256, and emits a release manifest JSON
  ready to upload to S3/R2 and register in NEURO Admin Control Center.
#>
param(
  [Parameter(Mandatory = $true)][string]$InstallerPath,
  [Parameter(Mandatory = $true)][string]$Version,
  [ValidateSet("stable", "beta")][string]$Channel = "stable",
  [string]$CertThumbprint = "",
  [string]$TimestampUrl = "http://timestamp.digicert.com",
  [string]$DownloadUrl = ""
)

$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $InstallerPath)) {
  throw "Installer not found: $InstallerPath"
}

if ($CertThumbprint) {
  $signtool = Get-Command signtool.exe -ErrorAction SilentlyContinue
  if (-not $signtool) {
    throw "signtool.exe not found in PATH. Install Windows SDK to sign installers."
  }
  & $signtool.Source sign /fd SHA256 /sha1 $CertThumbprint /tr $TimestampUrl /td SHA256 $InstallerPath
  if ($LASTEXITCODE -ne 0) {
    throw "Authenticode signing failed with exit code $LASTEXITCODE"
  }
}

$item = Get-Item -LiteralPath $InstallerPath
$sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $InstallerPath).Hash.ToLower()
$sig = Get-AuthenticodeSignature -LiteralPath $InstallerPath

$manifest = [ordered]@{
  version                 = $Version
  channel                 = $Channel
  platform                = "win32"
  arch                    = "x64"
  file_name               = $item.Name
  file_size               = $item.Length
  sha256                  = $sha
  authenticode_signed     = ($sig.Status -eq "Valid")
  authenticode_thumbprint = if ($sig.SignerCertificate) { $sig.SignerCertificate.Thumbprint } else { $null }
  authenticode_status     = [string]$sig.Status
  download_url            = $DownloadUrl
}

$outPath = "$InstallerPath.release-manifest.json"
$manifest | ConvertTo-Json -Depth 4 | Set-Content -Path $outPath -Encoding UTF8
Write-Output "Release manifest written to: $outPath"
Write-Output ($manifest | ConvertTo-Json -Depth 4)
