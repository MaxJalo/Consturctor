# Прямой маршрут к Exchange в обход happ / AdGuard VPN.
# Внутренний сервер: mail.turbo-don.ru и autodiscover.turbo-don.ru -> 192.168.1.129.
# Публичный A-адрес (сейчас 193.105.37.142) тоже уводится с туннеля: иначе Outlook
# идёт в системный прокси Happ 127.0.0.1:10809 и Windows спрашивает пароль домена.
# Запуск от администратора: powershell -NoProfile -ExecutionPolicy Bypass -File .\outlook-direct-route.ps1
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$LogPath = 'C:\Users\d.mangasaryan\AppData\Local\Temp\outlook-direct-route.log'
Start-Transcript -Path $LogPath -Force | Out-Null
trap {
  $_ | Out-String | Out-File -FilePath $LogPath -Append -Encoding utf8
  Stop-Transcript | Out-Null
  exit 1
}

$MailName = 'mail.turbo-don.ru'
$AutoName = 'autodiscover.turbo-don.ru'
$FallbackIp = '192.168.1.129'

function Test-SameSubnet([string]$ip, [string]$nicIp, [int]$prefix) {
  $ipBytes = [Net.IPAddress]::Parse($ip).GetAddressBytes()
  $nicBytes = [Net.IPAddress]::Parse($nicIp).GetAddressBytes()
  [Array]::Reverse($ipBytes)
  [Array]::Reverse($nicBytes)
  $ipNum = [BitConverter]::ToUInt32($ipBytes, 0)
  $nicNum = [BitConverter]::ToUInt32($nicBytes, 0)
  $bits = ('1' * $prefix).PadRight(32, '0')
  $mask = [Convert]::ToUInt32($bits, 2)
  return (($ipNum -band $mask) -eq ($nicNum -band $mask))
}

$resolved = $null
try {
  $resolved = Resolve-DnsName $MailName -Type A -DnsOnly -ErrorAction Stop |
    Where-Object { $_.IPAddress -match '^\d+\.\d+\.\d+\.\d+$' } |
    Select-Object -First 1 -ExpandProperty IPAddress
} catch {
  Write-Host "DNS A для $MailName не ответил, берём $FallbackIp"
}
if (-not $resolved) { $resolved = $FallbackIp }
Write-Host "Exchange IPv4: $resolved ($MailName)"

$aaaa = @()
try {
  $aaaa = @(Resolve-DnsName $MailName -Type AAAA -DnsOnly -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress } |
    Select-Object -ExpandProperty IPAddress)
} catch { }
if ($aaaa.Count) {
  Write-Host "DNS также отдал IPv6 (часто это подмена AdGuard/happ, не сам Exchange):"
  $aaaa | ForEach-Object { Write-Host "  $_" }
}

$lan = Get-NetIPConfiguration | Where-Object {
  $_.NetAdapter.Status -eq 'Up' -and
  $_.InterfaceAlias -notmatch 'happ|AdGuard|vEthernet|WSL|Loopback|Default Switch' -and
  $_.IPv4Address
} | Select-Object -First 1
if (-not $lan) { throw 'Не найден сетевой адаптер локальной сети (Ethernet).' }

$nicIp = $lan.IPv4Address[0].IPAddress
$prefix = [int]$lan.IPv4Address[0].PrefixLength
$alias = $lan.InterfaceAlias
$ifIndex = [int]$lan.InterfaceIndex
$gw = @($lan.IPv4DefaultGateway | Where-Object { $_.NextHop }) | Select-Object -First 1 -ExpandProperty NextHop
Write-Host "Интерфейс: $alias  $nicIp/$prefix  шлюз: $(if ($gw) { $gw } else { 'нет' })"

# Имя в hosts всегда смотрит на внутренний Exchange. Публичный A-адрес
# дополнительно получает /32, если DNS отдал что-то другое.
$targets = @($FallbackIp)
if ($resolved -and $resolved -ne $FallbackIp) { $targets += $resolved }

foreach ($ip in $targets) {
  $onLink = Test-SameSubnet $ip $nicIp $prefix
  $nextHop = '0.0.0.0'
  if (-not $onLink) {
    if (-not $gw) { throw "Адрес $ip не в подсети $nicIp/$prefix и у $alias нет шлюза." }
    $nextHop = $gw
  }
  Write-Host $(if ($onLink) { "Маршрут: $ip/32 прямо в локальную сеть" } else { "Маршрут: $ip/32 через $nextHop" })

  # New-NetRoute -PolicyStore PersistentStore на этой Windows возвращает ошибку 87.
  Get-NetRoute -DestinationPrefix "$ip/32" -ErrorAction SilentlyContinue |
    Where-Object { $_.InterfaceAlias -notmatch 'happ|AdGuard' } |
    Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
  $pref = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -Scope Global -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
  }
  & route.exe -p delete $ip mask 255.255.255.255 | Out-Null
  & route.exe -p add $ip mask 255.255.255.255 $nextHop metric 1 if $ifIndex | Out-Null
  $addExit = $LASTEXITCODE
  $ErrorActionPreference = $pref
  if ($addExit -ne 0) { throw "Не удалось добавить маршрут $ip/32 (route.exe $addExit)." }
}
Write-Host "Постоянные маршруты записаны."

$hostsPath = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
$marker = '# constructor-outlook-direct'
$lines = @(Get-Content -Path $hostsPath -ErrorAction SilentlyContinue)
$kept = @($lines | Where-Object { $_ -notmatch [regex]::Escape($marker) -and $_ -notmatch '^\s*#?\s*\d+\.\d+\.\d+\.\d+\s+(mail|autodiscover)\.turbo-don\.ru(\s|$)' })
$kept += "$FallbackIp $MailName $AutoName $marker"
Set-Content -Path $hostsPath -Value $kept -Encoding ascii
Write-Host "hosts: $MailName и $AutoName -> $FallbackIp (не публичный адрес, который забирает happ)."
Write-Host "Готово. Проверка: ping $FallbackIp  и  Resolve-DnsName $MailName -Type A"
Stop-Transcript | Out-Null
