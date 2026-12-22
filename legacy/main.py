# -*- coding: utf-8 -*-
"""系统入口：启动 PySide6 桌面应用。"""
import os
import sys

# 必须在导入 gui(进而导入 config/src)之前，先设好 OpenMP 冲突规避开关。
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

# legacy/ 提供 gui 包，项目根提供 config/src；两者都要在 sys.path 上
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))
sys.path.insert(0, _HERE)

from gui.app import main

if __name__ == "__main__":
    main()
