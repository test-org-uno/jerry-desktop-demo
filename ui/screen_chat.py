import json
from typing import Any, Dict
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit,
    QPushButton, QScrollArea, QFrame, QMenu, QGridLayout, QApplication
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QKeyEvent, QCursor

from config import config
from core.memory import memory
from core.agent import agent
from core.commands import route as route_command

PROVIDER_ICONS = {
    "gemini": "🌐",
    "openai": "🧠",
    "anthropic": "✴️",
    "ollama": "🦙",
    "groq": "⚡",
    "openrouter": "🔀"
}

class AgentWorker(QThread):
    user_msg_signal = Signal(str)
    thought_signal = Signal(str)
    tool_start_signal = Signal(str, dict)
    tool_result_signal = Signal(str, dict)
    assistant_msg_signal = Signal(str)
    status_signal = Signal(str)
    error_signal = Signal(str)
    finished_signal = Signal()

    def __init__(self, session_id: str, prompt: str):
        super().__init__()
        self.session_id = session_id
        self.prompt = prompt

    def run(self):
        try:
            for event in agent.run_turn(self.session_id, self.prompt):
                ev_type = event.get("type")
                if ev_type == "user_message":
                    self.user_msg_signal.emit(event["content"])
                elif ev_type == "thought":
                    self.thought_signal.emit(event["content"])
                elif ev_type == "tool_start":
                    self.tool_start_signal.emit(event["name"], event.get("args", {}))
                elif ev_type == "tool_result":
                    self.tool_result_signal.emit(event["name"], event.get("result", {}))
                elif ev_type == "assistant_message":
                    self.assistant_msg_signal.emit(event["content"])
                elif ev_type == "status":
                    self.status_signal.emit(event.get("message", ""))
                elif ev_type == "error":
                    self.error_signal.emit(event.get("message", ""))
        except Exception as e:
            self.error_signal.emit(f"Agent execution error: {str(e)}")
        finally:
            self.finished_signal.emit()


class PromptInputEdit(QTextEdit):
    submit_requested = Signal()

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if event.modifiers() & Qt.ShiftModifier:
                super().keyPressEvent(event)
            else:
                self.submit_requested.emit()
        else:
            super().keyPressEvent(event)


class ScreenChat(QWidget):
    open_sessions_requested = Signal()
    open_keys_requested = Signal()

    def __init__(self, session_id: str = "default", parent=None):
        super().__init__(parent)
        self.session_id = session_id
        self.worker = None
        self._init_ui()
        self.refresh_model_button()
        self.load_messages()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 1. Header Frame
        header = QFrame()
        header.setObjectName("ChatHeaderFrame")
        h_layout = QHBoxLayout(header)
        h_layout.setContentsMargins(14, 8, 14, 8)
        h_layout.setSpacing(10)

        # Model Selector Dropdown Button
        self.btn_model = QPushButton("🌐 Gemini 2.5 Pro  ▼")
        self.btn_model.setObjectName("ModelSelectorBtn")
        self.btn_model.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_model.clicked.connect(self.show_model_menu)
        h_layout.addWidget(self.btn_model)

        h_layout.addStretch()

        # Sessions Button
        self.btn_sessions = QPushButton("📚 Sessions")
        self.btn_sessions.setObjectName("SessionsHeaderBtn")
        self.btn_sessions.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_sessions.clicked.connect(self.open_sessions_requested.emit)
        h_layout.addWidget(self.btn_sessions)

        layout.addWidget(header)

        # 2. Main Chat Scroll Area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self.messages_container = QWidget()
        self.messages_container.setObjectName("MessagesWidget")
        self.messages_layout = QVBoxLayout(self.messages_container)
        self.messages_layout.setContentsMargins(14, 12, 14, 12)
        self.messages_layout.setSpacing(10)

        # Empty State Widget (Start a new conversation + 2x2 grid)
        self.empty_state_widget = QWidget()
        empty_layout = QVBoxLayout(self.empty_state_widget)
        empty_layout.setAlignment(Qt.AlignCenter)
        empty_layout.setSpacing(12)

        empty_badge = QLabel("💬")
        empty_badge.setObjectName("GlowingNeonBadge")
        empty_badge.setAlignment(Qt.AlignCenter)
        empty_badge.setStyleSheet("font-size: 26px; border-radius: 18px;")
        empty_layout.addWidget(empty_badge, alignment=Qt.AlignCenter)

        empty_title = QLabel("Start a new conversation")
        empty_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #ffffff;")
        empty_title.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(empty_title)

        empty_sub = QLabel("Ask anything, brainstorm ideas, write code,\nanalyze data, and more.")
        empty_sub.setStyleSheet("font-size: 12px; color: #94a3b8;")
        empty_sub.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(empty_sub)

        empty_layout.addSpacing(6)

        # 2x2 Suggestion Grid
        grid = QGridLayout()
        grid.setSpacing(8)

        pills = [
            ("✨ Explain a concept", "Explain how Windows UI Automation works without taking screenshots."),
            ("</> Help me code", "Open PowerShell and list the top 5 processes by memory usage."),
            ("📄 Summarize a document", "Check my desktop and summarize all text and markdown files."),
            ("💡 Brainstorm ideas", "Open Notepad and create a productive daily routine schedule.")
        ]

        for i, (label_text, prompt_text) in enumerate(pills):
            r, c = divmod(i, 2)
            btn = QPushButton(label_text)
            btn.setProperty("class", "StarterPill")
            btn.setCursor(QCursor(Qt.PointingHandCursor))
            btn.clicked.connect(lambda _, p=prompt_text: self.fill_prompt(p))
            grid.addWidget(btn, r, c)

        empty_layout.addLayout(grid)
        self.messages_layout.addWidget(self.empty_state_widget)
        self.messages_layout.addStretch()

        self.scroll_area.setWidget(self.messages_container)
        layout.addWidget(self.scroll_area)

        # Status Label
        self.status_label = QLabel("")
        self.status_label.setProperty("class", "StatusLabel")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.hide()
        layout.addWidget(self.status_label)

        # 3. Bottom Pill Input Frame
        self.input_frame = QFrame()
        self.input_frame.setObjectName("PillInputFrame")
        input_layout = QHBoxLayout(self.input_frame)
        input_layout.setContentsMargins(6, 4, 6, 4)
        input_layout.setSpacing(6)

        self.btn_attach = QPushButton("+")
        self.btn_attach.setObjectName("AttachBtn")
        self.btn_attach.setToolTip("Desktop Actions")
        self.btn_attach.clicked.connect(lambda: self.fill_prompt("Open Notepad and draft my meeting notes"))

        self.prompt_input = PromptInputEdit()
        self.prompt_input.setObjectName("PromptInputEdit")
        self.prompt_input.setFixedHeight(38)
        self.prompt_input.submit_requested.connect(self.on_send)

        self.btn_mic = QPushButton("🎙️")
        self.btn_mic.setObjectName("MicBtn")
        self.btn_mic.setToolTip("Voice / Shortcuts")

        self.btn_send = QPushButton("➤")
        self.btn_send.setObjectName("PillSendBtn")
        self.btn_send.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_send.clicked.connect(self.on_send)

        input_layout.addWidget(self.btn_attach)
        input_layout.addWidget(self.prompt_input)
        input_layout.addWidget(self.btn_mic)
        input_layout.addWidget(self.btn_send)

        layout.addWidget(self.input_frame)

    def refresh_model_button(self):
        provider = config.get("provider", "groq")
        model = config.get_active_model()
        icon = PROVIDER_ICONS.get(provider, "⚡")
        self.btn_model.setText(f"{icon} {provider.capitalize()} ({model})  ▼")
        self.prompt_input.setPlaceholderText(f"Message {provider.capitalize()} {model}...")

    def show_model_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #151724;
                border: 1px solid #2f344a;
                border-radius: 12px;
                padding: 6px;
                color: #e2e8f0;
            }
            QMenu::item {
                padding: 8px 24px 8px 12px;
                border-radius: 6px;
                font-size: 13px;
            }
            QMenu::item:selected {
                background-color: #7c3aed;
                color: #ffffff;
            }
            QMenu::separator {
                height: 1px;
                background: #2b2f42;
                margin: 4px 6px;
            }
        """)

        curr_prov = config.get("provider", "groq")
        options = [
            ("groq", "Groq (openai/gpt-oss-120b)"),
            ("gemini", "Google Gemini 2.5 Flash"),
            ("openai", "OpenAI GPT-4o-mini"),
            ("anthropic", "Claude 3.5 Sonnet"),
            ("ollama", "Ollama (Llama 3.2)")
        ]

        for p_id, p_label in options:
            icon = PROVIDER_ICONS.get(p_id, "•")
            check = "  ✓" if p_id == curr_prov else ""
            act = menu.addAction(f"{icon}  {p_label}{check}")
            act.triggered.connect(lambda _, pid=p_id: self.select_provider(pid))

        menu.addSeparator()
        act_add_key = menu.addAction("➕  Add API Key")
        act_add_key.triggered.connect(self.open_keys_requested.emit)

        act_manage = menu.addAction("⚙️  Manage Keys")
        act_manage.triggered.connect(self.open_keys_requested.emit)

        menu.exec(self.btn_model.mapToGlobal(self.btn_model.rect().bottomLeft()))

    def select_provider(self, provider_id: str):
        config.set("provider", provider_id)
        self.refresh_model_button()

    def fill_prompt(self, text: str):
        self.prompt_input.setText(text)
        self.prompt_input.setFocus()

    def clear_messages(self):
        while self.messages_layout.count() > 2:
            item = self.messages_layout.takeAt(1)
            if item.widget():
                item.widget().deleteLater()

    def load_messages(self):
        self.clear_messages()
        msgs = memory.get_messages(self.session_id, limit=50)

        if msgs:
            self.empty_state_widget.hide()
            for m in msgs:
                role = m["role"]
                content = m["content"]
                if role == "user":
                    self.add_user_bubble(content)
                elif role == "assistant" and content:
                    self.add_assistant_bubble(content)
                elif role == "tool":
                    self.add_tool_card(m.get("name") or "tool", content)
        else:
            self.empty_state_widget.show()
        self.scroll_to_bottom()

    def add_user_bubble(self, text: str):
        self.empty_state_widget.hide()
        row = QHBoxLayout()
        row.addStretch()

        bubble = QLabel(text)
        bubble.setProperty("class", "UserBubble")
        bubble.setWordWrap(True)
        bubble.setMaximumWidth(int(self.width() * 0.8))
        row.addWidget(bubble)

        self.messages_layout.insertLayout(self.messages_layout.count() - 1, row)
        self.scroll_to_bottom()

    def add_assistant_bubble(self, text: str):
        self.empty_state_widget.hide()
        row = QHBoxLayout()
        bubble = QLabel(text)
        bubble.setProperty("class", "AssistantBubble")
        bubble.setWordWrap(True)
        bubble.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bubble.setMaximumWidth(int(self.width() * 0.85))
        row.addWidget(bubble)
        row.addStretch()

        self.messages_layout.insertLayout(self.messages_layout.count() - 1, row)
        self.scroll_to_bottom()

    def add_tool_card(self, tool_name: str, details: Any):
        detail_str = json.dumps(details, ensure_ascii=False) if isinstance(details, dict) else str(details)
        card = QLabel(f"⚙️ <b>{tool_name}</b>: {detail_str[:160]}")
        card.setProperty("class", "ToolCard")
        card.setWordWrap(True)
        self.messages_layout.insertWidget(self.messages_layout.count() - 1, card)
        self.scroll_to_bottom()

    def scroll_to_bottom(self):
        QApplication.processEvents()
        sb = self.scroll_area.verticalScrollBar()
        sb.setValue(sb.maximum())

    def on_send(self):
        prompt = self.prompt_input.toPlainText().strip()
        if not prompt:
            return

        self.prompt_input.clear()

        # ------------------------------------------------------------------
        # Slash-command routing — handled BEFORE the agent/LLM.
        # Unknown /... commands are rejected here and never reach the LLM.
        # ------------------------------------------------------------------
        cmd_result = route_command(prompt)
        if cmd_result.handled:
            resp = cmd_result.response

            if cmd_result.error:
                self.add_assistant_bubble(f"⚠️ {resp}")
                return

            # Sentinel actions that require side-effects the GUI initiates
            if resp == "__new_session__":
                self.open_sessions_requested.emit()
                return

            if resp == "__list_sessions__":
                self.open_sessions_requested.emit()
                return

            if resp == "__show_screen__":
                from core.perception import perception
                import json
                state = perception.get_system_status()
                self.add_assistant_bubble(json.dumps(state, indent=2))
                return

            if resp == "__clear_screen__":
                self.clear_messages()
                return

            if resp in ("__list_free_models__", "__list_gemini_models__"):
                self.add_assistant_bubble(
                    "Model discovery is available in the CLI (/free-models or /gemini-models). "
                    "Use the model selector dropdown to switch providers in the GUI."
                )
                return

            # Text response (help, provider switch confirmation, etc.)
            self.add_assistant_bubble(resp)
            # Refresh the model button after any provider/model change
            if cmd_result.provider:
                self.refresh_model_button()
            return

        # Not a slash-command — forward to agent.
        self.btn_send.setEnabled(False)
        self.status_label.setText("Jerry is thinking & executing...")
        self.status_label.show()

        self.worker = AgentWorker(self.session_id, prompt)
        self.worker.user_msg_signal.connect(self.add_user_bubble)
        self.worker.assistant_msg_signal.connect(self.add_assistant_bubble)
        self.worker.tool_start_signal.connect(lambda name, args: self.add_tool_card(f"Executing {name}", args))
        self.worker.tool_result_signal.connect(lambda name, res: self.add_tool_card(f"Completed {name}", res))
        self.worker.status_signal.connect(lambda s: self.status_label.setText(s))
        self.worker.error_signal.connect(lambda err: self.add_assistant_bubble(f"⚠️ {err}"))
        self.worker.finished_signal.connect(self.on_worker_finished)
        self.worker.start()

    def on_worker_finished(self):
        self.btn_send.setEnabled(True)
        self.status_label.hide()
        self.prompt_input.setFocus()
