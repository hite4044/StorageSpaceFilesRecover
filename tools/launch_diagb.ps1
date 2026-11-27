$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/diag_boundary.py" -WorkingDirectory $root -Verb RunAs
