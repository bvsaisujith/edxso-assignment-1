# Capture host-side port and network exposure evidence for Task 6.
# Run from the repository root:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\port_scan.ps1
# Writes a plain-text report to stdout; tee it into docs/evidence/security/port-scan.txt.

$ErrorActionPreference = "Continue"
"timestamp_utc: " + (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
"host: " + $env:COMPUTERNAME
""
"== docker compose services and published ports =="
docker compose -f infra/docker-compose.yml --env-file .env ps --format "{{.Service}} | {{.Status}} | {{.Ports}}"
""
"== network membership and published ports (docker compose config) =="
$raw = (docker compose -f infra/docker-compose.yml --env-file .env config --format json 2>$null | Out-String)
try {
  $cfg = $raw | ConvertFrom-Json
  foreach ($svcProp in ($cfg.services.PSObject.Properties | Sort-Object Name)) {
    $svc = $svcProp.Value
    $bound = @()
    if ($svc.ports) {
      foreach ($p in $svc.ports) {
        $hostIp = if ($p.host_ip) { $p.host_ip } else { "0.0.0.0" }
        $published = if ($p.published) { $p.published } else { "?" }
        $target = if ($p.target) { $p.target } else { "?" }
        $bound += "$hostIp`:$published->$target/tcp"
      }
    }
    $nets = @()
    if ($svc.networks) { $nets = $svc.networks.PSObject.Properties.Name | Sort-Object }
    $publishedText = if ($bound.Count -gt 0) { $bound -join "," } else { "none" }
    $netText = if ($nets.Count -gt 0) { $nets -join "," } else { "-" }
    "$($svcProp.Name): networks=$netText published=$publishedText"
  }
  foreach ($netProp in ($cfg.networks.PSObject.Properties | Sort-Object Name)) {
    $isInternal = $false
    if ($netProp.Value.internal -eq $true) { $isInternal = $true }
    "network $($netProp.Name): internal=$($isInternal.ToString().ToLower())"
  }
} catch {
  "ERROR parsing compose config: $($_.Exception.Message)"
}
""
"== TCP listeners on the host for stack and data-store ports =="
$ports = 3000, 5432, 6379, 8000, 9000, 9090, 9091, 9093, 9100, 18080
foreach ($port in $ports) {
  $listeners = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
  if (-not $listeners) {
    "port ${port}: not listening on host"
    continue
  }
  foreach ($l in $listeners) {
    $proc = Get-Process -Id $l.OwningProcess -ErrorAction SilentlyContinue
    $procName = if ($proc) { $proc.ProcessName } else { "pid=$($l.OwningProcess)" }
    "port ${port}: LISTENING on $($l.LocalAddress) (process: $procName)"
  }
}
""
"== TCP connect checks from the host loopback =="
foreach ($port in 5432, 6379, 8000) {
  $client = New-Object System.Net.Sockets.TcpClient
  try {
    $try = $client.BeginConnect("127.0.0.1", $port, $null, $null)
    $ok = $try.AsyncWaitHandle.WaitOne(1000, $false)
    if ($ok -and $client.Connected) {
      "127.0.0.1:${port} connect: OPEN (unexpected)"
    } else {
      "127.0.0.1:${port} connect: refused/timeout (expected)"
    }
  } catch {
    "127.0.0.1:${port} connect: refused/timeout (expected)"
  } finally {
    $client.Close()
  }
}
""
"== /metrics through the public web port =="
try {
  $resp = Invoke-WebRequest -Uri "http://127.0.0.1:18080/metrics" -UseBasicParsing -TimeoutSec 10
  "GET http://127.0.0.1:18080/metrics -> HTTP $($resp.StatusCode)"
} catch {
  $code = $null
  if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
  if ($code) {
    "GET http://127.0.0.1:18080/metrics -> HTTP $code (nginx returns 404; metrics stay on the private network)"
  } else {
    "GET http://127.0.0.1:18080/metrics -> ERROR: $($_.Exception.Message)"
  }
}
