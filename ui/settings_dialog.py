import httpx
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QComboBox, QMessageBox, QWidget, QGroupBox, QScrollArea
)
from PySide6.QtCore import Qt, Signal
from config import (
    config, discover_openrouter_free_models, test_openrouter_connection,
    test_gemini_connection, get_supported_gemini_models, redact_secrets
)
from ui.styles import DIALOG_STYLESHEET

def mask_key_preview(key: str) -> str:
    """Returns a safe masked representation of an API key."""
    if not key:
        return ""
    if len(key) <= 8:
        return "••••••••"
    return f"{key[:6]}••••••••{key[-4:]}"

class SettingsDialog(QDialog):
    settings_saved = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Jerry - API Keys & Model Setup")
        self.resize(460, 640)
        self.setStyleSheet(DIALOG_STYLESHEET)
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint)
        self._init_ui()
        self.load_values()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        # Header
        head_layout = QHBoxLayout()
        title = QLabel("🔑 Connect AI Models & API Keys")
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #f8fafc;")
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(26, 26)
        close_btn.setStyleSheet("background: transparent; color: #94a3b8; border: none; font-size: 14px; font-weight: bold;")
        close_btn.clicked.connect(self.close)
        head_layout.addWidget(title)
        head_layout.addStretch()
        head_layout.addWidget(close_btn)
        layout.addLayout(head_layout)

        subtitle = QLabel("Choose your active provider or configure API keys below.")
        subtitle.setStyleSheet("color: #94a3b8; font-size: 12px; margin-bottom: 6px;")
        layout.addWidget(subtitle)

        # Scroll area for provider sections
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        scroll_widget = QWidget()
        scroll_layout = QVBoxLayout(scroll_widget)
        scroll_layout.setContentsMargins(0, 0, 8, 0)
        scroll_layout.setSpacing(14)

        # 1. Active Provider Dropdown
        active_box = QGroupBox("⚡ Active Brain Provider")
        active_box.setStyleSheet("QGroupBox { font-weight: bold; color: #a5b4fc; border: 1px solid #312e81; border-radius: 8px; margin-top: 6px; padding-top: 14px; }")
        active_layout = QVBoxLayout(active_box)
        self.active_provider_combo = QComboBox()
        self.active_provider_combo.addItem("Groq (Ultra-Fast)", "groq")
        self.active_provider_combo.addItem("OpenRouter (400+ Models, Free Tier Available)", "openrouter")
        self.active_provider_combo.addItem("Google Gemini", "gemini")
        self.active_provider_combo.addItem("OpenAI (GPT-4o / mini)", "openai")
        self.active_provider_combo.addItem("Ollama (100% Local)", "ollama")
        active_layout.addWidget(self.active_provider_combo)
        scroll_layout.addWidget(active_box)

        # 2. OpenRouter Key (New First-Class Provider)
        or_box = QGroupBox("🔀 OpenRouter (Multi-Model & Free Tier)")
        or_box.setStyleSheet("QGroupBox { font-weight: bold; color: #38bdf8; border: 1px solid #0369a1; border-radius: 8px; margin-top: 6px; padding-top: 14px; }")
        or_layout = QVBoxLayout(or_box)
        
        self.or_status_lbl = QLabel("⚪ Not configured")
        self.or_status_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
        or_layout.addWidget(self.or_status_lbl)

        self.or_key_input = QLineEdit()
        self.or_key_input.setEchoMode(QLineEdit.Password)
        self.or_key_input.setPlaceholderText("Paste OpenRouter API Key (sk-or-v1-...)")
        or_layout.addWidget(self.or_key_input)

        or_model_lbl = QLabel("Model Selection (Free & Tool-Supporting Models):")
        or_model_lbl.setStyleSheet("font-size: 11px; color: #cbd5e1; margin-top: 4px;")
        or_layout.addWidget(or_model_lbl)

        self.or_model_combo = QComboBox()
        self.or_model_combo.setEditable(True)
        self.or_model_combo.addItem("nvidia/nemotron-3.5-lightning:free")
        self.or_model_combo.addItem("google/gemma-4-31b-it:free")
        self.or_model_combo.addItem("google/gemma-4-26b-a4b-it:free")
        self.or_model_combo.addItem("meta-llama/llama-3.3-70b-instruct:free")
        self.or_model_combo.addItem("openrouter/free")
        or_layout.addWidget(self.or_model_combo)

        or_btn_row = QHBoxLayout()
        self.test_or_btn = QPushButton("Test OpenRouter Connection")
        self.test_or_btn.setProperty("class", "SecondaryBtn")
        self.test_or_btn.clicked.connect(self.on_test_openrouter)

        self.discover_or_btn = QPushButton("Refresh Free Models")
        self.discover_or_btn.setProperty("class", "SecondaryBtn")
        self.discover_or_btn.clicked.connect(self.on_discover_openrouter_models)

        or_btn_row.addWidget(self.test_or_btn)
        or_btn_row.addWidget(self.discover_or_btn)
        or_layout.addLayout(or_btn_row)

        scroll_layout.addWidget(or_box)

        # 3. Groq Key
        groq_box = QGroupBox("Groq Key (Default - gsk_...)")
        groq_box.setStyleSheet("QGroupBox { font-weight: bold; color: #fdba74; border: 1px solid #7c2d12; border-radius: 8px; margin-top: 6px; padding-top: 14px; }")
        groq_layout = QVBoxLayout(groq_box)
        self.groq_status_lbl = QLabel("⚪ Not configured")
        self.groq_status_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
        groq_layout.addWidget(self.groq_status_lbl)
        self.groq_key_input = QLineEdit()
        self.groq_key_input.setEchoMode(QLineEdit.Password)
        self.groq_key_input.setPlaceholderText("Paste Groq API Key or set GROQ_API_KEY in .env")
        self.groq_model_input = QLineEdit()
        self.groq_model_input.setPlaceholderText("Model: openai/gpt-oss-120b")
        groq_layout.addWidget(self.groq_key_input)
        groq_layout.addWidget(self.groq_model_input)
        scroll_layout.addWidget(groq_box)

        # 4. Google Gemini Key
        gemini_box = QGroupBox("Google Gemini Key (Free & Fast)")
        gemini_box.setStyleSheet("QGroupBox { font-weight: bold; color: #93c5fd; border: 1px solid #1e3a5f; border-radius: 8px; margin-top: 6px; padding-top: 14px; }")
        gemini_layout = QVBoxLayout(gemini_box)
        self.gemini_status_lbl = QLabel("⚪ Not configured")
        self.gemini_status_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
        gemini_layout.addWidget(self.gemini_status_lbl)
        self.gemini_key_input = QLineEdit()
        self.gemini_key_input.setEchoMode(QLineEdit.Password)
        self.gemini_key_input.setPlaceholderText("Paste Gemini API Key (AIzaSy...)")
        gemini_layout.addWidget(self.gemini_key_input)

        gemini_model_lbl = QLabel("Model Selection (Gemini & Gemma Models):")
        gemini_model_lbl.setStyleSheet("font-size: 11px; color: #cbd5e1; margin-top: 4px;")
        gemini_layout.addWidget(gemini_model_lbl)

        self.gemini_model_combo = QComboBox()
        self.gemini_model_combo.setEditable(True)
        self.gemini_model_combo.addItem("gemini-2.5-flash")
        self.gemini_model_combo.addItem("gemma-4-31b-it")
        self.gemini_model_combo.addItem("gemma-4-26b-a4b-it")
        self.gemini_model_combo.addItem("gemini-1.5-pro")
        self.gemini_model_combo.addItem("gemini-1.5-flash")
        gemini_layout.addWidget(self.gemini_model_combo)

        gemini_btn_row = QHBoxLayout()
        self.test_gemini_btn = QPushButton("Test Gemini Connection")
        self.test_gemini_btn.setProperty("class", "SecondaryBtn")
        self.test_gemini_btn.clicked.connect(self.on_test_gemini)
        gemini_btn_row.addWidget(self.test_gemini_btn)
        gemini_layout.addLayout(gemini_btn_row)

        scroll_layout.addWidget(gemini_box)

        # 5. OpenAI Key
        openai_box = QGroupBox("OpenAI Key")
        openai_box.setStyleSheet("QGroupBox { font-weight: bold; color: #86efac; border: 1px solid #14532d; border-radius: 8px; margin-top: 6px; padding-top: 14px; }")
        openai_layout = QVBoxLayout(openai_box)
        self.openai_status_lbl = QLabel("⚪ Not configured")
        self.openai_status_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")
        openai_layout.addWidget(self.openai_status_lbl)
        self.openai_key_input = QLineEdit()
        self.openai_key_input.setEchoMode(QLineEdit.Password)
        self.openai_key_input.setPlaceholderText("Paste OpenAI API Key (sk-...)")
        self.openai_model_input = QLineEdit()
        self.openai_model_input.setPlaceholderText("Model: gpt-4o-mini")
        openai_layout.addWidget(self.openai_key_input)
        openai_layout.addWidget(self.openai_model_input)
        scroll_layout.addWidget(openai_box)

        # 6. Ollama (Local)
        ollama_box = QGroupBox("Ollama (Local Server)")
        ollama_box.setStyleSheet("QGroupBox { font-weight: bold; color: #cbd5e1; border: 1px solid #334155; border-radius: 8px; margin-top: 6px; padding-top: 14px; }")
        ollama_layout = QVBoxLayout(ollama_box)
        self.ollama_url_input = QLineEdit()
        self.ollama_url_input.setPlaceholderText("http://localhost:11434")
        self.ollama_model_input = QLineEdit()
        self.ollama_model_input.setPlaceholderText("Model: llama3.2")
        
        test_ollama_btn = QPushButton("Test Ollama Connection")
        test_ollama_btn.setProperty("class", "SecondaryBtn")
        test_ollama_btn.clicked.connect(self.on_test_ollama)

        ollama_layout.addWidget(self.ollama_url_input)
        ollama_layout.addWidget(self.ollama_model_input)
        ollama_layout.addWidget(test_ollama_btn)
        scroll_layout.addWidget(ollama_box)

        scroll.setWidget(scroll_widget)
        layout.addWidget(scroll)

        # Action Buttons
        btn_layout = QHBoxLayout()
        self.save_btn = QPushButton("Save & Connect")
        self.save_btn.setProperty("class", "ActionBtn")
        self.save_btn.clicked.connect(self.on_save)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("class", "SecondaryBtn")
        self.cancel_btn.clicked.connect(self.close)

        btn_layout.addWidget(self.save_btn)
        btn_layout.addWidget(self.cancel_btn)
        layout.addLayout(btn_layout)

    def load_values(self):
        curr_provider = config.get("provider", "groq")
        idx = self.active_provider_combo.findData(curr_provider)
        if idx >= 0:
            self.active_provider_combo.setCurrentIndex(idx)

        # OpenRouter Key status & masked preview
        or_key = config.get_api_key("openrouter")
        if or_key:
            self.or_status_lbl.setText(f"🟢 Configured: {mask_key_preview(or_key)}")
            self.or_status_lbl.setStyleSheet("font-size: 11px; color: #4ade80;")
            self.or_key_input.setPlaceholderText(f"Configured: {mask_key_preview(or_key)} (leave blank to keep)")
        else:
            self.or_status_lbl.setText("⚪ Not configured (set OPENROUTER_API_KEY in .env or paste below)")
            self.or_status_lbl.setStyleSheet("font-size: 11px; color: #94a3b8;")

        # Groq Key status
        groq_key = config.get_api_key("groq")
        if groq_key:
            self.groq_status_lbl.setText(f"🟢 Configured: {mask_key_preview(groq_key)}")
            self.groq_status_lbl.setStyleSheet("font-size: 11px; color: #4ade80;")
            self.groq_key_input.setPlaceholderText(f"Configured: {mask_key_preview(groq_key)} (leave blank to keep)")
        else:
            self.groq_status_lbl.setText("⚪ Not configured")

        # Gemini Key status
        gem_key = config.get_api_key("gemini")
        if gem_key:
            self.gemini_status_lbl.setText(f"🟢 Configured: {mask_key_preview(gem_key)}")
            self.gemini_status_lbl.setStyleSheet("font-size: 11px; color: #4ade80;")
            self.gemini_key_input.setPlaceholderText(f"Configured: {mask_key_preview(gem_key)} (leave blank to keep)")

        # OpenAI Key status
        oai_key = config.get_api_key("openai")
        if oai_key:
            self.openai_status_lbl.setText(f"🟢 Configured: {mask_key_preview(oai_key)}")
            self.openai_status_lbl.setStyleSheet("font-size: 11px; color: #4ade80;")
            self.openai_key_input.setPlaceholderText(f"Configured: {mask_key_preview(oai_key)} (leave blank to keep)")

        self.ollama_url_input.setText(config.get("ollama_base_url", "http://localhost:11434"))

        # Load models
        models = config.get("selected_models", {})
        or_model = models.get("openrouter", "nvidia/nemotron-3.5-lightning:free")
        idx_or = self.or_model_combo.findText(or_model)
        if idx_or >= 0:
            self.or_model_combo.setCurrentIndex(idx_or)
        else:
            self.or_model_combo.setEditText(or_model)

        gem_model = models.get("gemini", "gemini-2.5-flash")
        idx_gem = self.gemini_model_combo.findText(gem_model)
        if idx_gem >= 0:
            self.gemini_model_combo.setCurrentIndex(idx_gem)
        else:
            self.gemini_model_combo.setEditText(gem_model)
        self.groq_model_input.setText(models.get("groq", "openai/gpt-oss-120b"))
        self.openai_model_input.setText(models.get("openai", "gpt-4o-mini"))
        self.ollama_model_input.setText(models.get("ollama", "llama3.2"))

    def on_test_openrouter(self):
        key = self.or_key_input.text().strip() or config.get_api_key("openrouter")
        if not key:
            QMessageBox.warning(self, "OpenRouter Key Missing", "Please enter an OpenRouter API key first or configure OPENROUTER_API_KEY in .env.")
            return
        res = test_openrouter_connection(key)
        if res.get("success"):
            QMessageBox.information(self, "OpenRouter Connected", res.get("message", "Connected successfully!"))
        else:
            QMessageBox.critical(self, "OpenRouter Connection Failed", res.get("message", "Failed to connect to OpenRouter."))

    def on_discover_openrouter_models(self):
        free_models = discover_openrouter_free_models(support_tools_only=True)
        self.or_model_combo.clear()
        for m in free_models:
            self.or_model_combo.addItem(m["id"])
        QMessageBox.information(self, "Free Models Discovered", f"Loaded {len(free_models)} free, tool-supporting models from OpenRouter!")

    def on_test_gemini(self):
        key = self.gemini_key_input.text().strip() or config.get_api_key("gemini")
        if not key:
            QMessageBox.warning(self, "Gemini Key Missing", "Please enter a Gemini API key first or configure GEMINI_API_KEY in .env.")
            return
        model = self.gemini_model_combo.currentText().strip() or "gemma-4-31b-it"
        res = test_gemini_connection(key, model=model)
        if res.get("success"):
            QMessageBox.information(self, "Gemini Connected", res.get("message", "Connected successfully!"))
        else:
            QMessageBox.critical(self, "Gemini Connection Failed", res.get("message", "Failed to connect to Gemini API."))

    def on_test_ollama(self):
        url = self.ollama_url_input.text().strip().rstrip("/")
        try:
            r = httpx.get(f"{url}/api/version", timeout=3.0)
            if r.status_code == 200:
                ver = r.json().get("version", "unknown")
                QMessageBox.information(self, "Ollama Online", f"Connected to Ollama successfully! (Version: {ver})")
            else:
                QMessageBox.warning(self, "Ollama Error", f"Ollama returned HTTP status {r.status_code}")
        except Exception as e:
            QMessageBox.critical(self, "Ollama Offline", f"Could not connect to Ollama at {url}.\nEnsure Ollama is running (`ollama serve`).\n\nError: {e}")

    def on_save(self):
        # Save provider
        selected_provider = self.active_provider_combo.currentData()
        config.set("provider", selected_provider)

        # Save keys if new text was typed
        if self.or_key_input.text().strip():
            config.set_api_key("openrouter", self.or_key_input.text().strip())
        if self.gemini_key_input.text().strip():
            config.set_api_key("gemini", self.gemini_key_input.text().strip())
        if self.groq_key_input.text().strip():
            config.set_api_key("groq", self.groq_key_input.text().strip())
        if self.openai_key_input.text().strip():
            config.set_api_key("openai", self.openai_key_input.text().strip())

        # Save Ollama URL
        ollama_url = self.ollama_url_input.text().strip()
        if ollama_url:
            config.set("ollama_base_url", ollama_url)

        # Save models
        if self.or_model_combo.currentText().strip():
            config.set_active_model("openrouter", self.or_model_combo.currentText().strip())
        if self.gemini_model_combo.currentText().strip():
            config.set_active_model("gemini", self.gemini_model_combo.currentText().strip())
        if self.groq_model_input.text().strip():
            config.set_active_model("groq", self.groq_model_input.text().strip())
        if self.openai_model_input.text().strip():
            config.set_active_model("openai", self.openai_model_input.text().strip())
        if self.ollama_model_input.text().strip():
            config.set_active_model("ollama", self.ollama_model_input.text().strip())

        self.settings_saved.emit()
        self.close()
