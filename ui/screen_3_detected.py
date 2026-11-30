from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QFrame
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor
from config import config

class Screen3Detected(QWidget):
    back_clicked = Signal()
    start_chatting_clicked = Signal()
    add_another_key_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.detected_info = {}
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 20)
        layout.setSpacing(14)

        # 1. Subheader
        head_layout = QHBoxLayout()
        head_layout.setSpacing(8)

        self.btn_back = QPushButton("←")
        self.btn_back.setObjectName("WinControlBtn")
        self.btn_back.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_back.setStyleSheet("font-size: 16px; font-weight: bold;")
        self.btn_back.clicked.connect(self.back_clicked.emit)
        head_layout.addWidget(self.btn_back)

        title_lbl = QLabel("API Key Detected")
        title_lbl.setObjectName("StepSubHeader")
        head_layout.addWidget(title_lbl)

        head_layout.addStretch()
        layout.addLayout(head_layout)

        layout.addSpacing(6)

        # 2. Detected Card Frame
        self.card = QFrame()
        self.card.setObjectName("DetectedCardFrame")
        card_layout = QHBoxLayout(self.card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(12)

        # Company Icon
        self.icon_lbl = QLabel("🌐")
        self.icon_lbl.setStyleSheet("font-size: 24px;")
        card_layout.addWidget(self.icon_lbl)

        # Company Title & Model
        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)

        self.title_lbl = QLabel("Google Gemini")
        self.title_lbl.setObjectName("DetectedProviderTitle")

        self.model_lbl = QLabel("Model: gemini-2.5-flash")
        self.model_lbl.setObjectName("DetectedModelSubtitle")

        text_layout.addWidget(self.title_lbl)
        text_layout.addWidget(self.model_lbl)
        card_layout.addLayout(text_layout)

        card_layout.addStretch()

        # Green Checkmark Circle Badge
        check_lbl = QLabel("✓")
        check_lbl.setObjectName("GreenCheckBadge")
        check_lbl.setAlignment(Qt.AlignCenter)
        card_layout.addWidget(check_lbl)

        layout.addWidget(self.card)

        layout.addSpacing(8)

        # 3. Action Button 1: Start Chatting → (Solid Purple)
        self.btn_start = QPushButton("Start Chatting  →")
        self.btn_start.setObjectName("BtnStartChatting")
        self.btn_start.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_start.clicked.connect(self.on_start_clicked)
        layout.addWidget(self.btn_start)

        # 4. Action Button 2: Add Another Key (Secondary)
        self.btn_add_another = QPushButton("Add Another Key")
        self.btn_add_another.setObjectName("BtnAddAnotherKey")
        self.btn_add_another.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_add_another.clicked.connect(self.add_another_key_clicked.emit)
        layout.addWidget(self.btn_add_another)

        layout.addStretch()

    def set_detected_info(self, info: dict):
        self.detected_info = info
        self.icon_lbl.setText(info.get("icon", "🌐"))
        self.title_lbl.setText(info.get("name", "AI Provider"))
        self.model_lbl.setText(f"Model: {info.get('model', '')}")

    def on_start_clicked(self):
        prov = self.detected_info.get("provider", "gemini")
        model = self.detected_info.get("model", "gemini-2.5-flash")
        key = self.detected_info.get("key", "")

        if key:
            config.set_api_key(prov, key)
        config.set("provider", prov)
        config.set_active_model(prov, model)

        self.start_chatting_clicked.emit()
