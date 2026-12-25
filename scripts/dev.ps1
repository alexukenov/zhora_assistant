$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\desktop")
if (-not (Test-Path "node_modules")) {
  npm install
}
npm start
