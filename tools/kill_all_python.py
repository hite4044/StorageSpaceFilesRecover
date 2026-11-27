import subprocess, sys
# 杀掉全部 python.exe（本脚本自身是提权的）
r = subprocess.run(["taskkill", "/F", "/IM", "python.exe"],
                   capture_output=True, text=True)
print(r.stdout)
print(r.stderr)
