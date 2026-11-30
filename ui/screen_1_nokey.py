from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor

class Screen1NoKey(QWidget):
    add_key_clicked = Signal()
    connect_ollama_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignCenter)

        layout.addStretch()

        # Big Glowing Sparkle Emblem
        sparkle_lbl = QLabel("✦")
        sparkle_lbl.setObjectName("LargeSparkleEmblem")
        sparkle_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(sparkle_lbl)

        # Title
        title_lbl = QLabel("No API Key Yet")
        title_lbl.setObjectName("NoKeyTitle")
        title_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(title_lbl)

        # Subtitle
        sub_lbl = QLabel("Add an API key to start\nchatting with Jerry.")
        sub_lbl.setObjectName("NoKeySubtitle")
        sub_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(sub_lbl)

        layout.addSpacing(16)

        # Button 1: + Add New API Key (Solid Purple)
        self.btn_add_key = QPushButton("+ Add New API Key")
        self.btn_add_key.setObjectName("BtnAddNewKey")
        self.btn_add_key.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_add_key.clicked.connect(self.add_key_clicked.emit)
        layout.addWidget(self.btn_add_key)

        # Button 2: Connect to Ollama (Outline)
        self.btn_ollama = QPushButton("🦙 Connect to Ollama")
        self.btn_ollama.setObjectName("BtnConnectOllama")
        self.btn_ollama.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_ollama.clicked.connect(self.connect_ollama_clicked.emit)
        layout.addWidget(self.btn_ollama)

        layout.addStretch()
