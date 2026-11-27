# Launch extract_session.py elevated with a visible console.
$root = Split-Path -Parent $PSScriptRoot   # tools/ -> project root
Start-Process -FilePath 'D:\Python310\python.exe' `
    -ArgumentList 'tools/extract_session.py' `
    -WorkingDirectory $root `
    -Verb RunAs
