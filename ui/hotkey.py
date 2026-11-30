import keyboard
from PySide6.QtCore import QObject, Signal

class GlobalHotkeyListener(QObject):
    hotkey_triggered = Signal()

    def __init__(self, hotkey: str = "ctrl+space", parent=None):
        super().__init__(parent)
        self.hotkey = hotkey
        self._is_running = False

    def start(self):
        try:
            keyboard.add_hotkey(self.hotkey, self._on_triggered)
            self._is_running = True
            print(f"[Jerry Hotkey] Global hotkey registered: {self.hotkey}")
        except Exception as e:
            print(f"[Jerry Hotkey] Could not register global hotkey '{self.hotkey}': {e}")

    def _on_triggered(self):
        self.hotkey_triggered.emit()

    def stop(self):
        if self._is_running:
            try:
                keyboard.remove_hotkey(self._on_triggered)
            except Exception:
                pass
            self._is_running = False
