$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/recheck_score1.py" -WorkingDirectory $root -Verb RunAs
