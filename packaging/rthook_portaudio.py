"""PyInstaller runtime hook: on Linux, let sounddevice find the PortAudio library packaged with the app.

sounddevice looks for it with ctypes.util.find_library("portaudio"), which on Linux only searches the system's
library folders, never the app's own. (macOS and Windows builds use the copy inside sounddevice's own package.)"""

import ctypes.util
import glob
import os
import sys

if sys.platform.startswith("linux"):
    _bundled = sorted(glob.glob(os.path.join(sys._MEIPASS, "libportaudio.so*")))
    if _bundled:
        _system_find_library = ctypes.util.find_library

        def _find_library(name):
            return _bundled[0] if name == "portaudio" else _system_find_library(name)

        ctypes.util.find_library = _find_library
