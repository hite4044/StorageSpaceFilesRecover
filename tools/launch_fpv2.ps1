$root = Split-Path -Parent $PSScriptRoot
Start-Process -FilePath "D:\Python310\python.exe" -ArgumentList "-u","tools/fp_index_v2.py" -WorkingDirectory $root -Verb RunAs
