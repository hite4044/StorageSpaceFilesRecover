$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/chain_anchor.py" -WorkingDirectory $root -Verb RunAs
