$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/verify_zero.py" -WorkingDirectory $root -Verb RunAs
