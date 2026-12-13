#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
双下肢功能动作评估系统 V2.0 启动脚本
"""

import os
import sys
import tkinter as tk


def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(script_dir)

    required_modules = [
        "mat_profile.py",
        "assessment_protocol.py",
        "assessment_database.py",
        "patient_manager_ui.py",
        "detection_wizard_ui.py",
        "pressure_sensor_ui.py",
    ]
    missing = [m for m in required_modules if not os.path.exists(m)]
    if missing:
        print(f"缺少关键模块: {', '.join(missing)}")
        sys.exit(1)

    from assessment_database import assessment_db  # noqa: F401
    from pressure_sensor_ui import main as launch_main

    launch_main()


if __name__ == "__main__":
    main()
