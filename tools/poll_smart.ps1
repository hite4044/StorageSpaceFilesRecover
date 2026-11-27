$pdmap = @{}
Get-CimInstance Win32_DiskDrive | ForEach-Object {
  $n = $_.DeviceID -replace '\\\\.\\PHYSICALDRIVE', ''
  if ($n -match '^\d+$') { $pdmap[$_.PNPDeviceID.ToUpper()] = [int]$n }
}
$res = @()
Get-CimInstance -Namespace root/wmi -ClassName MSStorageDriver_FailurePredictData -ErrorAction SilentlyContinue | ForEach-Object {
  $key = $_.InstanceName.ToUpper()
  $pd = $null
  foreach ($k in $pdmap.Keys) { if ($key -eq $k -or $key.StartsWith($k)) { $pd = $pdmap[$k]; break } }
  if ($null -eq $pd) { return }
  $vs = $_.VendorSpecific
  $c5 = -1; $c6 = -1
  for ($off = 2; $off + 12 -le $vs.Length; $off += 12) {
    $id = $vs[$off]
    if ($id -eq 197 -or $id -eq 198) {
      $raw = [long]0
      for ($b = 0; $b -lt 6; $b++) { $raw += [long]$vs[$off + 5 + $b] * [math]::Pow(256, $b) }
      if ($id -eq 197) { $c5 = $raw } else { $c6 = $raw }
    }
  }
  $res += [pscustomobject]@{ pd = $pd; c5 = $c5; c6 = $c6; inst = $_.InstanceName }
}
Get-PhysicalDisk -ErrorAction SilentlyContinue | ForEach-Object {
  $pd = [int]$_.DeviceId
  $have = $false
  foreach ($r in $res) { if ($r.pd -eq $pd) { $have = $true } }
  if (-not $have) {
    $rc = $_ | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue
    if ($rc) { $res += [pscustomobject]@{ pd = $pd; c5 = -1; c6 = -1; inst = "rc";
      unc = [int]($rc.ReadErrorsUncorrected); cor = [int]($rc.ReadErrorsCorrected) } }
  }
}
$res | Sort-Object pd | Format-Table pd, c5, c6, unc, cor, inst -AutoSize
