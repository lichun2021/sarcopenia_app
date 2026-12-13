# -*- mode: python ; coding: utf-8 -*-
"""
双下肢功能动作评估系统 V2.0 — 正式交付目录版（onedir）PyInstaller 规格文件：
  - 彻底排除 scipy / FastAPI / 旧版 V1 模块，大幅瘦身体积
  - 关闭 UPX 以消除医院杀毒软件误报并实现秒级启动
  - 配合 installer/LowerLimbAssessApp.iss 编译为正规 Windows 安装包（Setup.exe）
"""

a = Analysis(
    ['pressure_sensor_ui.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('config.ini', '.'),
        ('icon.ico', '.'),
    ],
    hiddenimports=[
        # Tkinter and GUI
        'tkinter', 'tkinter.ttk', 'tkinter.scrolledtext', 'tkinter.messagebox',
        'tkinter.filedialog', 'tkinter.simpledialog',

        # Standard library
        'threading', 'time', 'os', 'json', 'sqlite3', 'datetime', 'configparser',
        'subprocess', 'pathlib', 'uuid', 'math', 'base64', 'io', 'csv', 're',
        'logging', 'logging.handlers', 'typing', 'queue', 'sys', 'shutil',
        'tempfile', 'webbrowser', 'hashlib', 'zipfile', 'ctypes', 'winreg',
        'urllib.request', 'urllib.parse', 'contextlib', 'dataclasses',

        # Third-party core packages (lean V2.0 — zero scipy, zero FastAPI/Uvicorn)
        'serial', 'serial.tools', 'serial.tools.list_ports',
        'PIL', 'PIL.Image', 'PIL.ImageTk', 'PIL.ImageDraw', 'PIL.ImageFont',
        'numpy',
        'matplotlib', 'matplotlib.pyplot', 'matplotlib.backends.backend_tkagg',
        'matplotlib.backends.backend_agg', 'matplotlib.figure',
        'matplotlib.colors', 'matplotlib.font_manager', 'matplotlib.patches',
        'jinja2',
        'reportlab', 'reportlab.platypus', 'reportlab.lib.pagesizes',
        'reportlab.lib.styles', 'reportlab.lib.colors',
        'reportlab.pdfbase', 'reportlab.pdfbase.pdfmetrics', 'reportlab.pdfbase.ttfonts',

        # Project V2.0 modules
        'app_version', 'app_runtime', 'security_utils',
        'updater', 'update_dialog_ui', 'stance_diagram',
        'mat_profile', 'assessment_protocol', 'assessment_config',
        'assessment_database', 'settings_dialog_ui',
        'serial_interface', 'data_processor', 'visualization',
        'device_config', 'window_manager', 'patient_manager_ui',
        'detection_wizard_ui', 'analysis_job', 'logger_utils',
        'run_detection_system',
        'assessment_engine', 'assessment_engine.preprocessor',
        'assessment_engine.analyzers', 'assessment_engine.scorer',
        'assessment_engine.comparator', 'assessment_engine.body_map_svg',
        'assessment_engine.trend_charts', 'assessment_engine.report_visuals',
        'assessment_engine.pdf_report',
    ],
    hookspath=[],
    hooksconfig={'matplotlib': {'backends': ['TkAgg', 'Agg']}},
    runtime_hooks=['pyinstaller_portable.py'],
    excludes=[
        'scipy',
        'openpyxl',
        'pytest',
        'tkinter.test',
        'lib2to3',
        'pydoc_data',
        'jupyter', 'notebook', 'IPython',
        'fastapi', 'uvicorn', 'sqlalchemy', 'starlette', 'pydantic',
        'sarcneuro_service', 'sarcopenia_database', 'multi_port_interface',
        'integration_ui', 'detection_step_ui', 'patient_info_dialog', 'data_converter',
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LowerLimbAssessApp',
    icon='icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='LowerLimbAssessApp',
)
