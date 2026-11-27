$root = Split-Path -Parent $PSScriptRoot
$env:RECOVER_EXT = "dng"
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/extract_session.py" -WorkingDirectory $root -Verb RunAs
