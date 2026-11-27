# -*- coding: utf-8 -*-
"""全量重提 wrapper：进程内设置 RECOVER_ALL 后调用提取器（规避提权丢环境变量）。"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["RECOVER_ALL"] = r"D:\Recovery_R\recovered_all_v2"
import extract_session
extract_session.main()
