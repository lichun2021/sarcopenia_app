# -*- mode: python ; coding: utf-8 -*-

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
        'logging', 'typing', 'queue', 'sys', 'shutil', 'tempfile', 'webbrowser',
        'hashlib', 'zipfile', 'urllib.request', 'urllib.parse',

        # Third-party core packages (lean V2.0 — no FastAPI/Uvicorn needed)
        'serial', 'serial.tools', 'serial.tools.list_ports',
        'PIL', 'PIL.Image', 'PIL.ImageTk', 'PIL.ImageDraw', 'PIL.ImageFont',
        'numpy', 'scipy', 'scipy.ndimage', 'scipy.signal',
        'matplotlib', 'matplotlib.pyplot', 'matplotlib.backends.backend_tkagg',
        'matplotlib.backends.backend_agg', 'matplotlib.figure',
        'matplotlib.colors', 'matplotlib.font_manager',
        'jinja2',
        'reportlab', 'reportlab.platypus', 'reportlab.lib.pagesizes',
        'reportlab.pdfbase.pdfmetrics', 'reportlab.pdfbase.ttfonts',

        # Project V2.0 modules
        'app_version', 'updater', 'update_dialog_ui', 'stance_diagram',
        'mat_profile', 'assessment_protocol', 'assessment_database',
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
    excludes=['jupyter', 'notebook', 'IPython', 'fastapi', 'uvicorn', 'sqlalchemy'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='SarcopeniaApp',
    icon='icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
