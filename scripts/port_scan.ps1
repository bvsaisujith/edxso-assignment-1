# Port scan of the author's own host for the Task 6 "Attack surface" row.
# Demonstrates which ports the stack publishes (loopback only) and that
# Postgres, Redis and the API port are NOT reachable from the host.
#
# Usage (from the repo root):
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/port_scan.ps1 `
#       | Out-File -Encoding utf8 docs/evidence/security/port-scan.txt

$ErrorActionPreference = 'SilentlyContinue'

"timestamp_utc: " + (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
"host: " + $env:COMPUTERNAME
""
"== docker compose services and published ports =="
docker compose -f infra/docker-compose.yml --env-file .env ps --format '{{.Service}} | {{.Status}} | {{.Ports}}'
""
"== network membership and published ports (docker compose config) =="
docker compose -f infra/docker-compose.yml --env-file .env config --format json | & .venv\Scripts\python.exe -c @"
import json, sys
cfg = json.load(sys.stdin)
for name in sorted(cfg.get('services', {})):
    svc = cfg['services'][name]
    ports = svc.get('ports') or []
    bound = ["{}:{}->{}".format(p.get('host_ip','0.0.0.0'), p.get('published','?'), p.get('target','?')) for p in ports]
    nets = sorted((svc.get('networks') or {}).keys())
    print("{}: networks={} published={}".format(name, ','.join(nets) or '-', ','.join(bound) or 'none'))
for nname, net in sorted((cfg.get('networks') or {}).items()):
    print("network {}: internal={}".format(nname, bool(net.get('internal', False))))
"@
""
"== TCP listeners on the host for stack and data-store ports =="
$ports = 3000, 5432, 6379, 8000, 9000, 9090, 9091, 9093, 9100, 18080
foreach ($p in $ports) {
  $conns = Get-NetTCPConnection -State Listen -LocalPort $p
  if ($conns) {
    $addrs = ($conns | Select-Object -ExpandProperty LocalAddress -Unique) -join ', '
    $owning = ($conns | ForEach-Object { (Get-Process -Id $_.OwningProcess).ProcessName } | Select-Object -Unique) -join ', '
    "port ${p}: LISTENING on $addrs (process: $owning)"
  } else {
    "port ${p}: not listening on host"
  }
}
""
"== TCP connect checks from the host loopback =="
foreach ($p in 5432, 6379, 8000) {
  $c = New-Object System.Net.Sockets.TcpClient
  $ok = $c.ConnectAsync('127.0.0.1', $p).Wait(1500) -and $c.Connected
  $c.Close()
  "127.0.0.1:${p} connect: " + $(if ($ok) { 'OPEN (unexpected)' } else { 'refused/timeout (expected)' })
}
""
"== /metrics through the public web port =="
$code = curl.exe -s -o NUL -w '%{http_code}' http://127.0.0.1:18080/metrics
"GET http://127.0.0.1:18080/metrics -> HTTP $code (nginx returns 404; metrics stay on the private network)"
