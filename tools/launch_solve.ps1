$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/solve_bind.py","--read" -WorkingDirectory $root -Verb RunAs
