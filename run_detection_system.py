#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
智能肌少症检测系统 V2.0 启动脚本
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
    from pressure_sensor_ui import PressureSensorUI

    root = tk.Tk()
    app = PressureSensorUI(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    root.mainloop()


if __name__ == "__main__":
    main()
