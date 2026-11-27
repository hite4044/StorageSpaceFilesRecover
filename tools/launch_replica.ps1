$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/check_replicas.py" -WorkingDirectory $root -Verb RunAs
