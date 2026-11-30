import sys
import os

# Ensure current directory is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

from ui.corner_widget import JerryCornerWidget
from ui.hotkey import GlobalHotkeyListener
from config import config

def main():
    # Setup High DPI scaling
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("Jerry v-- 2.0")
    app.setQuitOnLastWindowClosed(False)

    print("=" * 55)
    print("  🚀 Jerry v-- 2.0: Autonomous Desktop Agent (v1: OS Native)")
    print("=" * 55)
    print("  • Corner HUD: Running")
    print(f"  • Active Provider: {config.get('provider')}")
    print(f"  • Model: {config.get_active_model()}")
    print("  • Perception: Windows UI Automation (Zero Screenshots)")
    print("  • Hotkey: Ctrl+Space (Summon / Toggle)")
    print("=" * 55)

    widget = JerryCornerWidget()
    widget.show()

    # Register global hotkey
    hotkey_key = config.get("hotkey", "ctrl+space")
    listener = GlobalHotkeyListener(hotkey=hotkey_key)
    listener.hotkey_triggered.connect(widget.toggle_visibility)
    listener.start()

    try:
        sys.exit(app.exec())
    finally:
        listener.stop()

if __name__ == "__main__":
    main()
