# Office network beside Happ, for every computer that installs Orchestrator.
# Route 192.168.0.0/16 via the physical gateway, lift Happ's block on DNS port 53,
# send turbo-don.ru to the office DNS, and pin the mail and domain-controller names.
# The first install asks for administrator once, copies this file to ProgramData,
# and registers the scheduled task. Later runs of that task stay elevated.
# An app update must not replace that copy or ask for administrator again.
# A missing Happ install or a missing gateway must not fail the setup.
$ErrorActionPreference = 'Continue'
$markerPath = Join-Path $env:ProgramData 'Orchestrator\lan-route.installed'
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
  if (Test-Path -LiteralPath $markerPath) { exit 0 }
  if (-not $PSCommandPath) { exit 0 }
  try {
    $proc = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -ArgumentList @(
      '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', $PSCommandPath
    ) -Verb RunAs -Wait -PassThru
    if ($proc -and $null -ne $proc.ExitCode) { exit $proc.ExitCode }
  } catch {
    # The user closed the permission prompt. The app install still continues.
  }
  exit 0
}
$logDir = Join-Path $env:ProgramData 'Orchestrator'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'lan-route.log'
$OfficeScript = Join-Path $logDir 'lan-route.ps1'
$OfficeMarker = Join-Path $logDir 'lan-route.installed'

function Write-Log([string]$Message) {
  Add-Content -Path $log -Value ("{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message)
}

function Save-OfficeMarker {
  if (-not (Test-Path -LiteralPath $OfficeMarker)) {
    Set-Content -LiteralPath $OfficeMarker -Value (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') -Encoding ascii
  }
}

function Install-PermanentScript {
  $current = ''
  if ($PSCommandPath) { $current = [IO.Path]::GetFullPath($PSCommandPath) }
  $permanent = [IO.Path]::GetFullPath($OfficeScript)
  if ($current -and (Test-Path -LiteralPath $OfficeScript) -and ($current -ne $permanent)) {
    Save-OfficeMarker
    Write-Log 'permanent script already installed, packaged copy skipped'
    exit 0
  }
  if ($current -and ($current -ne $permanent) -and -not (Test-Path -LiteralPath $OfficeScript)) {
    Copy-Item -LiteralPath $PSCommandPath -Destination $OfficeScript
    Write-Log 'permanent script installed'
  }
}

Install-PermanentScript

$OfficeDns = @('192.168.1.1', '192.168.1.198')

function Set-OfficeHosts {
  $path = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
  $marker = '# orchestrator-office'
  $wanted = @(
    "192.168.5.82 mail.turbo-don.ru autodiscover.turbo-don.ru $marker"
    "192.168.1.198 w8kmail.turbo-don.ru $marker"
    "192.168.1.1 w8kdc.turbo-don.ru $marker"
  )
  $current = @(Get-Content -Path $path -ErrorAction SilentlyContinue)
  $kept = @($current | Where-Object {
      $_ -notmatch [regex]::Escape($marker) -and
      $_ -notmatch '(?i)\b(mail|autodiscover|w8kmail|w8kdc)\.turbo-don\.ru\b'
    })
  $new = @($kept + $wanted)
  if (($current -join "`n") -eq ($new -join "`n")) {
    Write-Log 'hosts already set'
    return
  }
  Set-Content -Path $path -Value $new -Encoding ascii
  Write-Log 'hosts updated'
}

function Set-OfficeNrpt {
  $namespace = '.turbo-don.ru'
  $rules = @(Get-DnsClientNrptRule -ErrorAction SilentlyContinue | Where-Object {
      $_.Namespace -match '(?i)turbo-don\.ru'
    })
  if ($rules.Count -eq 0) {
    Add-DnsClientNrptRule -Namespace $namespace -NameServers $OfficeDns -Comment 'Orchestrator office DNS' | Out-Null
    Write-Log 'nrpt added'
    return
  }
  foreach ($rule in $rules) {
    $have = @($rule.NameServers)
    $missing = @($OfficeDns | Where-Object { $have -notcontains $_ })
    if ($missing.Count -eq 0) {
      Write-Log 'nrpt already set'
      continue
    }
    Set-DnsClientNrptRule -Name $rule.Name -NameServers $OfficeDns | Out-Null
    Write-Log 'nrpt updated'
  }
}

function Test-TaskRunsOfficeScript([string]$Name) {
  $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
  if (-not $task) { return $false }
  foreach ($action in @($task.Actions)) {
    if ([string]$action.Arguments -like "*$OfficeScript*") { return $true }
  }
  return $false
}

function Register-OfficeDnsTask {
  # Happ puts the port-53 block back every time the tunnel connects.
  # Logon alone misses that, so the same script runs every 5 minutes.
  if (-not (Test-Path -LiteralPath $OfficeScript)) { return }
  if (Test-TaskRunsOfficeScript 'OrchestratorOfficeDns') {
    Write-Log 'office dns task already set'
    return
  }
  $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
  $action = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$OfficeScript`""
  $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 365)
  $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
  Register-ScheduledTask -TaskName 'OrchestratorOfficeDns' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
  Write-Log 'office dns task registered'
}

function Register-OfficeLogonTask {
  if (-not (Test-Path -LiteralPath $OfficeScript)) { return }
  if (Test-TaskRunsOfficeScript 'OrchestratorLanRoute') {
    Write-Log 'logon task already set'
    return
  }
  $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
  $tr = "$ps -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $OfficeScript"
  & schtasks.exe /Create /F /TN 'OrchestratorLanRoute' /SC ONLOGON /RL HIGHEST /TR $tr | Out-Null
  if ($LASTEXITCODE -eq 0) {
    Write-Log 'logon task registered'
  } else {
    Write-Log "logon task failed: $LASTEXITCODE"
  }
}

function Clear-HappDnsBlock {
  # Happ (sing-box) blocks every connection to port 53 except through its tunnel.
  # Office DNS then never answers, and Windows cannot renew a Kerberos ticket.
  # The block lives in Happ's own WFP session, so it can be removed but not overridden.
  if (-not ('HappDnsBlock' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class HappDnsBlock {
  [DllImport("fwpuclnt.dll", EntryPoint = "FwpmEngineOpen0")]
  static extern uint Open(IntPtr server, uint authn, IntPtr id, IntPtr session, out IntPtr engine);
  [DllImport("fwpuclnt.dll", EntryPoint = "FwpmEngineClose0")]
  static extern uint Close(IntPtr engine);
  [DllImport("fwpuclnt.dll", EntryPoint = "FwpmFilterCreateEnumHandle0")]
  static extern uint CreateEnum(IntPtr engine, IntPtr template, out IntPtr handle);
  [DllImport("fwpuclnt.dll", EntryPoint = "FwpmFilterDestroyEnumHandle0")]
  static extern uint DestroyEnum(IntPtr engine, IntPtr handle);
  [DllImport("fwpuclnt.dll", EntryPoint = "FwpmFilterEnum0")]
  static extern uint Enum(IntPtr engine, IntPtr handle, uint count, out IntPtr entries, out uint returned);
  [DllImport("fwpuclnt.dll", EntryPoint = "FwpmFreeMemory0")]
  static extern void Free(ref IntPtr p);
  [DllImport("fwpuclnt.dll", EntryPoint = "FwpmFilterDeleteById0")]
  static extern uint DeleteById(IntPtr engine, ulong id);
  public static string Remove() {
    IntPtr engine;
    uint err = Open(IntPtr.Zero, 0xFFFFFFFFu, IntPtr.Zero, IntPtr.Zero, out engine);
    if (err != 0) return "open " + err.ToString("X");
    IntPtr handle;
    err = CreateEnum(engine, IntPtr.Zero, out handle);
    if (err != 0) { Close(engine); return "enum " + err.ToString("X"); }
    string result = "absent";
    int seen = 0;
    while (seen < 20000) {
      IntPtr entries;
      uint returned;
      err = Enum(engine, handle, 100, out entries, out returned);
      if (err != 0 || returned == 0) break;
      for (int i = 0; i < returned; i++) {
        IntPtr filter = Marshal.ReadIntPtr(entries, i * IntPtr.Size);
        IntPtr descPtr = Marshal.ReadIntPtr(filter, 24);
        string desc = descPtr == IntPtr.Zero ? "" : Marshal.PtrToStringUni(descPtr);
        if (desc == "block ipv4 dns") {
          ulong id = (ulong)Marshal.ReadInt64(filter, 176);
          uint del = DeleteById(engine, id);
          result = "id " + id + " delete " + del.ToString("X");
          Free(ref entries);
          DestroyEnum(engine, handle);
          Close(engine);
          return result;
        }
      }
      seen += (int)returned;
      Free(ref entries);
      if (returned < 100) break;
    }
    DestroyEnum(engine, handle);
    Close(engine);
    return result;
  }
}
'@
  }
  try {
    Write-Log ("dns block: " + [HappDnsBlock]::Remove())
  } catch {
    Write-Log ("dns block failed: " + $_.Exception.Message)
  }
}

try {
  Clear-HappDnsBlock
  foreach ($step in @('Set-OfficeHosts', 'Set-OfficeNrpt', 'Register-OfficeDnsTask', 'Register-OfficeLogonTask')) {
    try { & $step } catch { Write-Log ("$step failed: " + $_.Exception.Message) }
  }
  $adapters = @(Get-NetAdapter -ErrorAction SilentlyContinue)
  $happ = @($adapters | Where-Object {
      $_.Name -like 'happ-*' -or $_.InterfaceDescription -like '*Happ*'
    })
  $installed = $happ.Count -gt 0
  if (-not $installed) {
    $keys = @(
      'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
      'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
      'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    $app = Get-ItemProperty -Path $keys -ErrorAction SilentlyContinue |
      Where-Object { $_.DisplayName -like '*Happ*' } |
      Select-Object -First 1
    $installed = $null -ne $app
  }
  if (-not $installed) {
    $proc = Get-Process -ErrorAction SilentlyContinue |
      Where-Object { $_.ProcessName -like '*Happ*' } |
      Select-Object -First 1
    $svc = Get-Service -ErrorAction SilentlyContinue |
      Where-Object { $_.Name -like '*Happ*' -or $_.DisplayName -like '*Happ*' } |
      Select-Object -First 1
    $installed = ($null -ne $proc) -or ($null -ne $svc)
  }
  if (-not $installed) {
    Write-Log 'Happ is not installed, route skipped'
    Save-OfficeMarker
    exit 0
  }

  $happNames = @($happ | ForEach-Object { $_.Name })
  # Happ often replaces 0.0.0.0/0, so the physical gateway lives on the NIC, not in the winning default route.
  $nic = Get-NetIPConfiguration -ErrorAction SilentlyContinue |
    Where-Object {
      $_.NetAdapter.Status -eq 'Up' -and
      $_.IPv4DefaultGateway -and
      $_.IPv4DefaultGateway.NextHop -and
      ($happNames -notcontains $_.InterfaceAlias) -and
      $_.InterfaceAlias -notlike 'happ-*' -and
      $_.InterfaceDescription -notlike '*Happ*' -and
      $_.InterfaceAlias -notlike 'vEthernet*'
    } |
    Select-Object -First 1
  if ($nic) {
    $lan = [pscustomobject]@{
      InterfaceAlias = $nic.InterfaceAlias
      NextHop = $nic.IPv4DefaultGateway.NextHop
    }
  } else {
    $lan = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -AddressFamily IPv4 -ErrorAction SilentlyContinue |
      Where-Object {
        $_.NextHop -and $_.NextHop -ne '0.0.0.0' -and ($happNames -notcontains $_.InterfaceAlias)
      } |
      Sort-Object RouteMetric, InterfaceMetric |
      Select-Object -First 1
  }
  if (-not $lan) {
    Write-Log 'Happ is present, but no physical default gateway was found'
    Save-OfficeMarker
    exit 0
  }

  $prefix = '192.168.0.0/16'
  $same = Get-NetRoute -DestinationPrefix $prefix -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.InterfaceAlias -eq $lan.InterfaceAlias -and $_.NextHop -eq $lan.NextHop } |
    Select-Object -First 1
  if ($same) {
    Write-Log ("route already set: {0} via {1} dev {2}" -f $prefix, $lan.NextHop, $lan.InterfaceAlias)
    Save-OfficeMarker
    exit 0
  }

  Get-NetRoute -DestinationPrefix $prefix -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
  # Без -PolicyStore: на Windows 10 этот параметр отклоняется
  # («Invalid parameter PolicyStore PersistentStore»), и маршрут не создаётся.
  # Командлет и так пишет маршрут и в активное, и в постоянное хранилище.
  New-NetRoute -DestinationPrefix $prefix -InterfaceAlias $lan.InterfaceAlias -NextHop $lan.NextHop -RouteMetric 1 -ErrorAction Stop | Out-Null
  Write-Log ("added {0} via {1} dev {2}" -f $prefix, $lan.NextHop, $lan.InterfaceAlias)
  Save-OfficeMarker
  exit 0
} catch {
  Write-Log ("failed: {0}" -f $_.Exception.Message)
  exit 0
}
