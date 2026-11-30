import re
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QFrame, QMessageBox
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor
from config import config

PROVIDERS = [
    {"id": "groq", "name": "Groq", "model": "openai/gpt-oss-120b", "icon": "⚡"},
    {"id": "openrouter", "name": "OpenRouter", "model": "google/gemma-4-31b-it:free", "icon": "🔀"},
    {"id": "gemini", "name": "Google Gemini", "model": "gemini-2.5-flash", "icon": "🌐"},
    {"id": "openai", "name": "OpenAI", "model": "gpt-4o-mini", "icon": "🧠"},
    {"id": "anthropic", "name": "Claude", "model": "claude-3-5-sonnet", "icon": "✴️"},
]

def clean_key_text(raw: str) -> str:
    """Strips quotes, variable assignments (e.g. GEMINI_API_KEY=...), Bearer prefixes."""
    k = raw.strip()
    k = k.strip("\"'`;")
    if "=" in k:
        k = k.split("=")[-1].strip("\"' ")
    if k.lower().startswith("bearer "):
        k = k[7:].strip()
    return k

def detect_provider_from_key(key: str) -> str:
    k = clean_key_text(key)
    if not k:
        return ""
    if k.startswith("AIza"):
        return "gemini"
    elif k.startswith("gsk_"):
        return "groq"
    elif k.startswith("sk-or-"):
        return "openrouter"
    elif k.startswith("sk-ant-"):
        return "anthropic"
    elif k.startswith("sk-proj-") or k.startswith("sk-"):
        return "openai"
    return "gemini"  # Default to Gemini if ambiguous


class ScreenKeys(QWidget):
    back_requested = Signal()
    keys_saved = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.selected_provider_id = "groq"
        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(12)

        # 1. Header
        head_layout = QHBoxLayout()
        head_layout.setSpacing(8)

        self.btn_back = QPushButton("←")
        self.btn_back.setObjectName("BackToChatBtn")
        self.btn_back.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_back.setToolTip("Back")
        self.btn_back.clicked.connect(self.back_requested.emit)
        head_layout.addWidget(self.btn_back)

        title_lbl = QLabel("Connect AI Model")
        title_lbl.setObjectName("RecentSessionsTitle")
        head_layout.addWidget(title_lbl)

        head_layout.addStretch()
        layout.addLayout(head_layout)

        # Subtitle
        sub = QLabel("Paste your API key below. Choose your provider or let Jerry auto-detect it.")
        sub.setStyleSheet("color: #94a3b8; font-size: 12px; line-height: 1.4;")
        sub.setWordWrap(True)
        layout.addWidget(sub)

        # 2. Provider Pills Selector (Click to force/choose any provider)
        pills_layout = QHBoxLayout()
        pills_layout.setSpacing(6)
        self.provider_buttons = {}

        for p in PROVIDERS:
            btn = QPushButton(f"{p['icon']} {p['name']}")
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.setProperty("class", "FilterTabPill")
            btn.clicked.connect(lambda _, pid=p["id"]: self.select_provider(pid, manual=True))
            pills_layout.addWidget(btn)
            self.provider_buttons[p["id"]] = btn

        layout.addLayout(pills_layout)

        # 3. Key Input Container
        input_container = QFrame()
        input_container.setStyleSheet("""
            QFrame {
                background-color: #141624;
                border: 1px solid rgba(139, 92, 246, 0.4);
                border-radius: 14px;
                padding: 10px;
            }
        """)
        ic_layout = QVBoxLayout(input_container)
        ic_layout.setSpacing(8)

        lbl_input = QLabel("🔑 Paste Your API Key:")
        lbl_input.setStyleSheet("color: #f8fafc; font-weight: 600; font-size: 12px;")
        ic_layout.addWidget(lbl_input)

        # Input row with Show/Hide toggle
        row_input = QHBoxLayout()
        row_input.setSpacing(6)

        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.Password)
        self.key_input.setPlaceholderText("Paste your API key here...")
        self.key_input.setStyleSheet("""
            QLineEdit {
                background-color: #0e101a;
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-radius: 8px;
                padding: 10px 12px;
                color: #ffffff;
                font-size: 13px;
            }
            QLineEdit:focus {
                border: 1px solid #7c3aed;
            }
        """)
        self.key_input.textChanged.connect(self.on_key_typed)
        row_input.addWidget(self.key_input)

        self.btn_toggle_echo = QPushButton("👁️")
        self.btn_toggle_echo.setFixedSize(36, 36)
        self.btn_toggle_echo.setStyleSheet("""
            QPushButton {
                background-color: #1e2030;
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-radius: 8px;
                color: #cbd5e1;
            }
            QPushButton:hover {
                background-color: #2a2e45;
            }
        """)
        self.btn_toggle_echo.setToolTip("Show/Hide Key")
        self.btn_toggle_echo.clicked.connect(self.toggle_echo_mode)
        row_input.addWidget(self.btn_toggle_echo)

        ic_layout.addLayout(row_input)

        # 4. Live Provider Info Badge
        self.detection_badge = QLabel("✨ Paste your API key to connect")
        self.detection_badge.setStyleSheet("""
            QLabel {
                background-color: rgba(255, 255, 255, 0.04);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 8px;
                padding: 8px 12px;
                color: #94a3b8;
                font-size: 12px;
            }
        """)
        ic_layout.addWidget(self.detection_badge)

        layout.addWidget(input_container)

        # 5. Connect Button
        self.btn_connect = QPushButton("Connect && Start Chatting ➤")
        self.btn_connect.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_connect.setFixedHeight(44)
        self.btn_connect.setStyleSheet("""
            QPushButton {
                background-color: #7c3aed;
                color: #ffffff;
                border: none;
                border-radius: 12px;
                font-size: 14px;
                font-weight: 700;
            }
            QPushButton:hover {
                background-color: #6d28d9;
            }
            QPushButton:disabled {
                background-color: #2e2f42;
                color: #64748b;
            }
        """)
        self.btn_connect.setEnabled(False)
        self.btn_connect.clicked.connect(self.on_connect_clicked)
        layout.addWidget(self.btn_connect)

        layout.addStretch()

        # 6. Local Ollama Option
        ollama_frame = QFrame()
        ollama_frame.setStyleSheet("""
            QFrame {
                background-color: rgba(255, 255, 255, 0.03);
                border: 1px dashed rgba(255, 255, 255, 0.12);
                border-radius: 12px;
                padding: 10px 12px;
            }
        """)
        ol_layout = QHBoxLayout(ollama_frame)
        ol_icon = QLabel("🦙")
        ol_icon.setStyleSheet("font-size: 18px;")
        ol_text = QLabel("Want to run 100% locally with Ollama?")
        ol_text.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        btn_ol = QPushButton("Connect Ollama")
        btn_ol.setProperty("class", "SecondaryBtn")
        btn_ol.setStyleSheet("padding: 4px 10px; font-size: 11px;")
        btn_ol.clicked.connect(self.connect_local_ollama)

        ol_layout.addWidget(ol_icon)
        ol_layout.addWidget(ol_text)
        ol_layout.addStretch()
        ol_layout.addWidget(btn_ol)
        layout.addWidget(ollama_frame)

        self.select_provider("gemini", manual=False)

    def toggle_echo_mode(self):
        if self.key_input.echoMode() == QLineEdit.Password:
            self.key_input.setEchoMode(QLineEdit.Normal)
            self.btn_toggle_echo.setText("🔒")
        else:
            self.key_input.setEchoMode(QLineEdit.Password)
            self.btn_toggle_echo.setText("👁️")

    def select_provider(self, provider_id: str, manual: bool = False):
        self.selected_provider_id = provider_id
        for pid, btn in self.provider_buttons.items():
            is_active = (pid == provider_id)
            btn.setProperty("active", "true" if is_active else "false")
            btn.setStyle(btn.style())

        p_info = next((p for p in PROVIDERS if p["id"] == provider_id), PROVIDERS[0])
        key = clean_key_text(self.key_input.text())
        if key:
            self.detection_badge.setText(
                f"<b>{p_info['icon']} Provider: {p_info['name']}</b> &nbsp;•&nbsp; Model: <i>{p_info['model']}</i>"
            )
            self.detection_badge.setStyleSheet("""
                QLabel {
                    background-color: rgba(124, 58, 237, 0.18);
                    border: 1px solid #7c3aed;
                    border-radius: 8px;
                    padding: 8px 12px;
                    color: #e0e7ff;
                    font-size: 12px;
                }
            """)
            self.btn_connect.setEnabled(True)

    def load_values(self):
        curr_provider = config.get("provider", "groq")
        existing_key = config.get_api_key(curr_provider)
        self.select_provider(curr_provider, manual=False)
        if existing_key:
            self.key_input.setText(existing_key)

    def on_key_typed(self, text: str):
        cleaned = clean_key_text(text)
        if not cleaned:
            self.btn_connect.setEnabled(False)
            self.detection_badge.setText("✨ Paste your API key to connect")
            self.detection_badge.setStyleSheet("""
                QLabel {
                    background-color: rgba(255, 255, 255, 0.04);
                    border: 1px solid rgba(255, 255, 255, 0.08);
                    border-radius: 8px;
                    padding: 8px 12px;
                    color: #94a3b8;
                    font-size: 12px;
                }
            """)
            return

        # Auto-detect provider from prefix if possible
        auto_p = detect_provider_from_key(cleaned)
        if auto_p:
            self.select_provider(auto_p, manual=False)
        else:
            self.select_provider(self.selected_provider_id, manual=False)

        self.btn_connect.setEnabled(len(cleaned) > 5)

    def on_connect_clicked(self):
        raw_key = self.key_input.text()
        key = clean_key_text(raw_key)
        if not key:
            return

        prov = self.selected_provider_id
        p_info = next((p for p in PROVIDERS if p["id"] == prov), PROVIDERS[0])
        model = p_info["model"]

        # Save to configuration safely
        config.set_api_key(prov, key)
        config.set("provider", prov)
        config.set_active_model(prov, model)

        # Notify parent to switch to chat screen
        self.keys_saved.emit()

    def connect_local_ollama(self):
        config.set("provider", "ollama")
        config.set_active_model("ollama", "llama3.2")
        self.keys_saved.emit()
