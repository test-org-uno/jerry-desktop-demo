import json
import time
from datetime import datetime
from typing import Any, Dict
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit,
    QPushButton, QScrollArea, QFrame, QMenu, QApplication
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
    "groq": "⚡",
    "openrouter": "🔀",
    "anthropic": "✴️",
    "ollama": "🦙"
}

def format_current_time() -> str:
    return datetime.now().strftime("%I:%M %p").lstrip("0")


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
            self.error_signal.emit(f"Execution error: {str(e)}")
        finally:
            self.finished_signal.emit()


class ChatInputBox(QTextEdit):
    submit_requested = Signal()

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if event.modifiers() & Qt.ShiftModifier:
                super().keyPressEvent(event)
            else:
                self.submit_requested.emit()
        else:
            super().keyPressEvent(event)


class Screen4Chat(QWidget):
    open_sessions_requested = Signal()
    open_keys_requested = Signal()
    new_session_requested = Signal()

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

        # 1. Top Navigation Pills Bar [💬 Chat] [⏱️ Sessions] [🔑 API Keys] [⚙️]
        nav_bar = QFrame()
        nav_bar.setObjectName("TopNavPillBar")
        nav_l = QHBoxLayout(nav_bar)
        nav_l.setContentsMargins(14, 4, 14, 4)
        nav_l.setSpacing(6)

        self.tab_chat = QPushButton("💬 Chat")
        self.tab_chat.setProperty("class", "NavTabPill")
        self.tab_chat.setProperty("active", "true")

        self.tab_sessions = QPushButton("⏱️ Sessions")
        self.tab_sessions.setProperty("class", "NavTabPill")
        self.tab_sessions.setCursor(QCursor(Qt.PointingHandCursor))
        self.tab_sessions.clicked.connect(self.open_sessions_requested.emit)

        self.tab_keys = QPushButton("🔑 API Keys")
        self.tab_keys.setProperty("class", "NavTabPill")
        self.tab_keys.setCursor(QCursor(Qt.PointingHandCursor))
        self.tab_keys.clicked.connect(self.open_keys_requested.emit)

        self.tab_settings = QPushButton("⚙️")
        self.tab_settings.setProperty("class", "NavTabPill")
        self.tab_settings.setCursor(QCursor(Qt.PointingHandCursor))
        self.tab_settings.clicked.connect(self.open_keys_requested.emit)

        nav_l.addWidget(self.tab_chat)
        nav_l.addWidget(self.tab_sessions)
        nav_l.addWidget(self.tab_keys)
        nav_l.addStretch()
        nav_l.addWidget(self.tab_settings)
        layout.addWidget(nav_bar)

        # 2. Model Selector Bar [ 🟢 OpenAI • GPT-4o ▼ ] [+]
        model_bar = QFrame()
        model_bar.setObjectName("ModelBarFrame")
        mb_layout = QHBoxLayout(model_bar)
        mb_layout.setContentsMargins(14, 4, 14, 6)
        mb_layout.setSpacing(8)

        self.btn_model = QPushButton("🟢 Google Gemini • gemini-2.5-flash  ▼")
        self.btn_model.setObjectName("ActiveModelPill")
        self.btn_model.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_model.clicked.connect(self.show_model_menu)
        mb_layout.addWidget(self.btn_model, 1)

        self.btn_plus = QPushButton("+")
        self.btn_plus.setObjectName("PlusModelBtn")
        self.btn_plus.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_plus.setToolTip("Add new model / key")
        self.btn_plus.clicked.connect(self.open_keys_requested.emit)
        mb_layout.addWidget(self.btn_plus)

        layout.addWidget(model_bar)

        # 3. Chat Messages Scroll Area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self.messages_container = QWidget()
        self.messages_container.setObjectName("MessagesWidget")
        self.messages_layout = QVBoxLayout(self.messages_container)
        self.messages_layout.setContentsMargins(14, 8, 14, 8)
        self.messages_layout.setSpacing(12)
        self.messages_layout.addStretch()

        self.scroll_area.setWidget(self.messages_container)
        layout.addWidget(self.scroll_area)

        # Activity Status Label
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: #a855f7; font-size: 11px; padding: 2px 14px;")
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.hide()
        layout.addWidget(self.status_label)

        # 4. Bottom Pill Input Bar
        self.input_frame = QFrame()
        self.input_frame.setObjectName("BottomPillBar")
        in_layout = QHBoxLayout(self.input_frame)
        in_layout.setContentsMargins(6, 4, 6, 4)
        in_layout.setSpacing(6)

        btn_attach = QPushButton("📎")
        btn_attach.setObjectName("AttachBtn")
        btn_attach.setToolTip("Attach / Task shortcut")
        btn_attach.clicked.connect(lambda: self.prompt_input.setText("Inspect active window and list actionable controls"))

        self.prompt_input = ChatInputBox()
        self.prompt_input.setObjectName("ChatInputBox")
        self.prompt_input.setPlaceholderText("Type a message...")
        self.prompt_input.setFixedHeight(36)
        self.prompt_input.submit_requested.connect(self.on_send)

        btn_mic = QPushButton("🎙️")
        btn_mic.setObjectName("MicBtn")
        btn_mic.setToolTip("Voice / Shortcut")

        self.btn_send = QPushButton("➤")
        self.btn_send.setObjectName("SendArrowBtn")
        self.btn_send.setCursor(QCursor(Qt.PointingHandCursor))
        self.btn_send.clicked.connect(self.on_send)

        in_layout.addWidget(btn_attach)
        in_layout.addWidget(self.prompt_input)
        in_layout.addWidget(btn_mic)
        in_layout.addWidget(self.btn_send)
        layout.addWidget(self.input_frame)

        # 5. Bottom Quick Actions [+ New Session] [⏱️ Recent Sessions]
        bottom_quick = QFrame()
        bottom_quick.setStyleSheet("background: transparent; padding: 2px 14px 10px 14px;")
        bq_layout = QHBoxLayout(bottom_quick)
        bq_layout.setContentsMargins(0, 0, 0, 0)
        bq_layout.setSpacing(8)

        btn_new_sess = QPushButton("+ New Session")
        btn_new_sess.setProperty("class", "BottomQuickBtn")
        btn_new_sess.setCursor(QCursor(Qt.PointingHandCursor))
        btn_new_sess.clicked.connect(self.new_session_requested.emit)

        btn_rec_sess = QPushButton("⏱️ Recent Sessions")
        btn_rec_sess.setProperty("class", "BottomQuickBtn")
        btn_rec_sess.setCursor(QCursor(Qt.PointingHandCursor))
        btn_rec_sess.clicked.connect(self.open_sessions_requested.emit)

        bq_layout.addWidget(btn_new_sess)
        bq_layout.addStretch()
        bq_layout.addWidget(btn_rec_sess)
        layout.addWidget(bottom_quick)

    def refresh_model_button(self):
        prov = config.get("provider", "groq")
        model = config.get_active_model()
        prov_name = "Groq" if prov == "groq" else ("Google Gemini" if prov == "gemini" else ("OpenAI" if prov == "openai" else prov.capitalize()))
        self.btn_model.setText(f"🟢 {prov_name} • {model}  ▼")

    def show_model_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #131422;
                border: 1px solid #2e3348;
                border-radius: 10px;
                padding: 4px;
                color: #e2e8f0;
            }
            QMenu::item {
                padding: 8px 20px 8px 12px;
                border-radius: 6px;
            }
            QMenu::item:selected {
                background-color: #8b5cf6;
                color: #ffffff;
            }
        """)

        curr = config.get("provider", "groq")
        for pid, name, m in [
            ("groq", "Groq (Fast)", "openai/gpt-oss-120b"),
            ("gemini", "Google Gemini", "gemini-2.5-flash"),
            ("openai", "OpenAI", "GPT-4o"),
            ("anthropic", "Anthropic Claude", "claude-3-5-sonnet"),
            ("ollama", "Ollama", "llama3.2")
        ]:
            check = "  ✓" if pid == curr else ""
            act = menu.addAction(f"{name} ({m}){check}")
            act.triggered.connect(lambda _, p=pid, mod=m: self.switch_model(p, mod))

        menu.addSeparator()
        act_add = menu.addAction("+ Add Another Key")
        act_add.triggered.connect(self.open_keys_requested.emit)

        menu.exec(self.btn_model.mapToGlobal(self.btn_model.rect().bottomLeft()))

    def switch_model(self, provider_id: str, model_name: str):
        config.set("provider", provider_id)
        config.set_active_model(provider_id, model_name)
        self.refresh_model_button()

    def clear_messages(self):
        while self.messages_layout.count() > 1:
            item = self.messages_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def load_messages(self):
        self.clear_messages()
        msgs = memory.get_messages(self.session_id, limit=50)
        for m in msgs:
            role = m["role"]
            content = m["content"]
            ts = m.get("timestamp")
            time_str = datetime.fromtimestamp(ts).strftime("%I:%M %p").lstrip("0") if ts else format_current_time()
            if role == "user":
                self.add_user_bubble(content, time_str)
            elif role == "assistant" and content:
                self.add_assistant_bubble(content, time_str)
            elif role == "tool":
                self.add_tool_card(m.get("name") or "tool", content)
        self.scroll_to_bottom()

    def add_user_bubble(self, text: str, time_str: str = ""):
        if not time_str:
            time_str = format_current_time()

        col = QVBoxLayout()
        col.setSpacing(2)
        col.setAlignment(Qt.AlignRight)

        bubble = QLabel(text)
        bubble.setProperty("class", "UserChatBubble")
        bubble.setWordWrap(True)
        bubble.setMaximumWidth(int(self.width() * 0.8))
        col.addWidget(bubble, alignment=Qt.AlignRight)

        t_lbl = QLabel(time_str)
        t_lbl.setProperty("class", "MsgTimestamp")
        col.addWidget(t_lbl, alignment=Qt.AlignRight)

        self.messages_layout.insertLayout(self.messages_layout.count() - 1, col)
        self.scroll_to_bottom()

    def add_assistant_bubble(self, text: str, time_str: str = ""):
        if not time_str:
            time_str = format_current_time()

        container = QFrame()
        container.setProperty("class", "AssistantChatContainer")
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(8)
        row.setAlignment(Qt.AlignTop)

        # Sparkle avatar ✦
        avatar = QLabel("✦")
        avatar.setStyleSheet("font-size: 15px; color: #c084fc; font-weight: bold; padding-top: 2px;")
        row.addWidget(avatar, alignment=Qt.AlignTop)

        # Content column
        content_col = QVBoxLayout()
        content_col.setSpacing(4)

        msg_lbl = QLabel(text)
        msg_lbl.setProperty("class", "AssistantTextLabel")
        msg_lbl.setWordWrap(True)
        msg_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        msg_lbl.setMaximumWidth(int(self.width() * 0.85))
        content_col.addWidget(msg_lbl)

        # Bottom row: Timestamp + Action icons [📋 👍 👎 ···]
        actions_row = QHBoxLayout()
        actions_row.setSpacing(4)

        copy_btn = QPushButton("📋")
        copy_btn.setProperty("class", "MsgActionIcon")
        copy_btn.setToolTip("Copy text")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(text))

        thumbs_up = QPushButton("👍")
        thumbs_up.setProperty("class", "MsgActionIcon")

        thumbs_down = QPushButton("👎")
        thumbs_down.setProperty("class", "MsgActionIcon")

        more_btn = QPushButton("···")
        more_btn.setProperty("class", "MsgActionIcon")

        time_lbl = QLabel(time_str)
        time_lbl.setProperty("class", "MsgTimestamp")

        actions_row.addWidget(copy_btn)
        actions_row.addWidget(thumbs_up)
        actions_row.addWidget(thumbs_down)
        actions_row.addWidget(more_btn)
        actions_row.addStretch()
        actions_row.addWidget(time_lbl)

        content_col.addLayout(actions_row)
        row.addLayout(content_col)

        self.messages_layout.insertWidget(self.messages_layout.count() - 1, container)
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

            if resp == "__new_session__":
                self.new_session_requested.emit()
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

            self.add_assistant_bubble(resp)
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
