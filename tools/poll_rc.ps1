$rc = @()
Get-PhysicalDisk -ErrorAction SilentlyContinue | ForEach-Object {
  $c = $_ | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue
  if ($c) {
    $rc += [pscustomobject]@{ pd = [int]$_.DeviceId
      unc = [int]($c.ReadErrorsUncorrected); cor = [int]($c.ReadErrorsCorrected) }
  }
}
$rc | ConvertTo-Json -Compress
