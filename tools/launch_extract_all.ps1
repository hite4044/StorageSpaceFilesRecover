$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/run_reextract_all.py" -WorkingDirectory $root -Verb RunAs
