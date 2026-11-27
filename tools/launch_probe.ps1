$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/probe_state.py" -WorkingDirectory $root -Verb RunAs -Wait
