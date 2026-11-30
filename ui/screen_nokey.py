from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor

class ClickableCard(QFrame):
    clicked = Signal()

    def __init__(self, icon_str: str, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        self.setProperty("class", "ActionCard")
        self.setCursor(QCursor(Qt.PointingHandCursor))
        
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(14)

        # Icon
        icon_lbl = QLabel(icon_str)
        icon_lbl.setStyleSheet("font-size: 22px; background: transparent;")
        layout.addWidget(icon_lbl)

        # Texts
        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)
        title_lbl = QLabel(title)
        title_lbl.setProperty("class", "CardTitle")
        sub_lbl = QLabel(subtitle)
        sub_lbl.setProperty("class", "CardSubtitle")
        sub_lbl.setWordWrap(True)
        text_layout.addWidget(title_lbl)
        text_layout.addWidget(sub_lbl)
        layout.addLayout(text_layout)

        layout.addStretch()

        # Arrow
        arrow_lbl = QLabel("›")
        arrow_lbl.setProperty("class", "CardArrow")
        layout.addWidget(arrow_lbl)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
        else:
            super().mousePressEvent(event)


class ScreenNoKey(QWidget):
    open_add_key = Signal()
    connect_ollama = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Screen1Container")
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 24, 20, 20)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignCenter)

        layout.addStretch()

        # Glowing Purple Neon Badge in Center
        badge_container = QHBoxLayout()
        badge_container.setAlignment(Qt.AlignCenter)
        neon_badge = QLabel("💬")
        neon_badge.setObjectName("GlowingNeonBadge")
        neon_badge.setAlignment(Qt.AlignCenter)
        neon_badge.setStyleSheet("font-size: 28px;")
        badge_container.addWidget(neon_badge)
        layout.addLayout(badge_container)

        # Headline
        headline = QLabel("Connect a Model to Start Chatting")
        headline.setObjectName("Screen1Headline")
        headline.setAlignment(Qt.AlignCenter)
        layout.addWidget(headline)

        # Subtitle
        subtitle = QLabel("Use your own API key or run a local model with Ollama.")
        subtitle.setObjectName("Screen1Subtitle")
        subtitle.setAlignment(Qt.AlignCenter)
        layout.addWidget(subtitle)

        layout.addSpacing(12)

        # Action Card 1: Add API Key
        self.card_key = ClickableCard(
            "🔑",
            "Add API Key",
            "Connect OpenAI, Gemini, Anthropic, Groq, etc."
        )
        self.card_key.clicked.connect(self.open_add_key.emit)
        layout.addWidget(self.card_key)

        # Action Card 2: Connect to Ollama
        self.card_ollama = ClickableCard(
            "🦙",
            "Connect to Ollama",
            "Run models locally on your machine\n(e.g. Llama, Mistral, Qwen)"
        )
        self.card_ollama.clicked.connect(self.connect_ollama.emit)
        layout.addWidget(self.card_ollama)

        layout.addStretch()

        # Footer note
        footer = QLabel("ⓘ You can add or change models anytime from settings.")
        footer.setStyleSheet("color: #64748b; font-size: 11px;")
        footer.setAlignment(Qt.AlignCenter)
        layout.addWidget(footer)
