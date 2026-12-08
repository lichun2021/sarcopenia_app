"""Prepare the portable EXE's working directory before importing desktop modules."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryFile


def prepare_portable_directory():
    directory = Path(sys.executable).resolve().parent
    try:
        with TemporaryFile(dir=directory):
            pass
        data_directory = directory
    except PermissionError:
        data_directory = Path(os.environ["LOCALAPPDATA"]) / "SarcopeniaApp"
        data_directory.mkdir(parents=True, exist_ok=True)
    os.chdir(data_directory)
    for name in ("config.ini", "icon.ico"):
        source = directory / name
        if not source.is_file():
            source = Path(sys._MEIPASS) / name
        try:
            with (data_directory / name).open("xb") as output:
                output.write(source.read_bytes())
        except FileExistsError:
            pass
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(errors="backslashreplace")


prepare_portable_directory()
