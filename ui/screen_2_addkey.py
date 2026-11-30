import re
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QFrame
)
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QCursor

def clean_key(raw: str) -> str:
    k = raw.strip().strip("\"'`;")
    if "=" in k:
        k = k.split("=")[-1].strip("\"' ")
    if k.lower().startswith("bearer "):
        k = k[7:].strip()
    return k

def identify_provider(key: str) -> dict:
    k = clean_key(key)
    if k.startswith("AIza"):
        return {"provider": "gemini", "name": "Google Gemini", "model": "gemini-2.5-flash", "icon": "🌐"}
    elif k.startswith("gsk_"):
        return {"provider": "groq", "name": "Groq", "model": "llama-3.3-70b-versatile", "icon": "⚡"}
    elif k.startswith("sk-or-"):
        return {"provider": "openrouter", "name": "OpenRouter", "model": "google/gemma-4-31b-it:free", "icon": "🔀"}
    elif k.startswith("sk-ant-"):
        return {"provider": "anthropic", "name": "Anthropic Claude", "model": "claude-3-5-sonnet", "icon": "✴️"}
    elif k.startswith("sk-proj-") or k.startswith("sk-"):
        return {"provider": "openai", "name": "OpenAI", "model": "GPT-4o", "icon": "🧠"}
    elif "localhost" in k or k.startswith("http"):
        return {"provider": "ollama", "name": "Ollama", "model": "llama3.2", "icon": "🦙"}
    else:
        # Default smart fallback
        return {"provider": "gemini", "name": "Google Gemini", "model": "gemini-2.5-flash", "icon": "🌐"}


class Screen2AddKey(QWidget):
    back_clicked = Signal()
    key_detected = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.detect_timer = QTimer(self)
        self.detect_timer.setSingleShot(True)
        self.detect_timer.timeout.connect(self._do_detect)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 20)
        layout.setSpacing(14)

        # 1. Subheader with back arrow
        head_layout = QHBoxLayout()
        head_layout.setSpacing(8)

        self.btn_back = QPushButton("←")
        self.btn_back.setObjectName("WinControlBtn")
        self.btn_back.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_back.setStyleSheet("font-size: 16px; font-weight: bold;")
        self.btn_back.clicked.connect(self.back_clicked.emit)
        head_layout.addWidget(self.btn_back)

        title_lbl = QLabel("Add API Key")
        title_lbl.setObjectName("StepSubHeader")
        head_layout.addWidget(title_lbl)

        head_layout.addStretch()
        layout.addLayout(head_layout)

        # Subtitle
        sub_lbl = QLabel("Paste your API key and we'll\ndetect the provider and model.")
        sub_lbl.setStyleSheet("color: #94a3b8; font-size: 12px; line-height: 1.4;")
        layout.addWidget(sub_lbl)

        layout.addSpacing(6)

        # 2. Key Input Pill Box with Eye Toggle
        input_frame = QFrame()
        input_frame.setObjectName("KeyInputPillFrame")
        if_layout = QHBoxLayout(input_frame)
        if_layout.setContentsMargins(10, 4, 8, 4)
        if_layout.setSpacing(6)

        self.key_input = QLineEdit()
        self.key_input.setObjectName("KeyFieldInput")
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("Paste API key here...")
        self.key_input.textChanged.connect(self.on_text_changed)
        if_layout.addWidget(self.key_input)

        self.btn_eye = QPushButton("👁️")
        self.btn_eye.setObjectName("EyeToggleBtn")
        self.btn_eye.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_eye.clicked.connect(self.toggle_eye)
        if_layout.addWidget(self.btn_eye)

        layout.addWidget(input_frame)

        # 3. Detecting Status Box
        self.detecting_box = QFrame()
        self.detecting_box.setObjectName("DetectingBox")
        det_layout = QHBoxLayout(self.detecting_box)
        det_layout.setContentsMargins(12, 10, 12, 10)
        det_layout.setSpacing(10)

        spinner_lbl = QLabel("◌")
        spinner_lbl.setStyleSheet("font-size: 20px; color: #a855f7;")
        det_layout.addWidget(spinner_lbl)

        det_text_layout = QVBoxLayout()
        det_text_layout.setSpacing(2)
        lbl_status1 = QLabel("Detecting provider...")
        lbl_status1.setStyleSheet("color: #ffffff; font-weight: 600; font-size: 12px;")
        lbl_status2 = QLabel("Identifying company and model...")
        lbl_status2.setStyleSheet("color: #94a3b8; font-size: 11px;")
        det_text_layout.addWidget(lbl_status1)
        det_text_layout.addWidget(lbl_status2)
        det_layout.addLayout(det_text_layout)

        det_layout.addStretch()
        self.detecting_box.hide()
        layout.addWidget(self.detecting_box)

        layout.addStretch()

    def reset(self):
        self.key_input.clear()
        self.detecting_box.hide()

    def toggle_eye(self):
        if self.key_input.echoMode() == QLineEdit.Password:
            self.key_input.setEchoMode(QLineEdit.Normal)
        else:
            self.key_input.setEchoMode(QLineEdit.Password)

    def on_text_changed(self, text: str):
        cleaned = clean_key(text)
        if len(cleaned) >= 8:
            self.detecting_box.show()
            self.detect_timer.start(450) # Smooth 450ms detection feel
        else:
            self.detecting_box.hide()

    def _do_detect(self):
        raw = self.key_input.text()
        cleaned = clean_key(raw)
        info = identify_provider(cleaned)
        info["key"] = cleaned
        self.key_detected.emit(info)
