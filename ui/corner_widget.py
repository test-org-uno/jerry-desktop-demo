import sys
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QStackedWidget, QFrame, QApplication
)
from PySide6.QtCore import Qt, QPoint, Signal
from PySide6.QtGui import QCursor

from config import config
from core.memory import memory
from ui.styles import MAIN_STYLESHEET
from ui.screen_1_nokey import Screen1NoKey
from ui.screen_2_addkey import Screen2AddKey
from ui.screen_3_detected import Screen3Detected
from ui.screen_4_chat import Screen4Chat
from ui.screen_sessions import ScreenSessions


class MinimizedBubble(QWidget):
    """The floating circular sparkle badge when minimized (Always On Screen)."""
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint |
            Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(54, 54)
        self.setCursor(QCursor(Qt.PointingHandCursor))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        badge = QLabel("✦")
        badge.setObjectName("FloatingMinimizedBadge")
        badge.setAlignment(Qt.AlignCenter)
        badge.setStyleSheet("font-size: 24px; color: #ffffff;")
        layout.addWidget(badge)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()


class JerryCornerWidget(QWidget):
    """
    Jerry 2.0 Master Widget:
    Implements the exact 4-step wizard + full chat + minimized floating badge.
    """

    def __init__(self):
        super().__init__()
        self.drag_position = QPoint()
        self.current_session_id = config.get("current_session_id", "default")
        self.is_pinned = True

        self._init_window()
        self._init_ui()
        self.reposition_to_corner()

        # Minimized Bubble
        self.bubble = MinimizedBubble()
        self.bubble.clicked.connect(self.restore_from_bubble)

        self.determine_initial_screen()

    def _init_window(self):
        self.setWindowTitle("Jerry 2.0")
        self.setWindowFlags(
            Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint |
            Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setStyleSheet(MAIN_STYLESHEET)
        self.resize(360, 540)

    def _init_ui(self):
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)

        self.container = QFrame()
        self.container.setObjectName("CentralContainer")
        container_layout = QVBoxLayout(self.container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(0)

        # Titlebar: [✦ Jerry 2.0]  [📌] [─] [✕]
        self.titlebar = QFrame()
        self.titlebar.setObjectName("TitlebarFrame")
        tb_layout = QHBoxLayout(self.titlebar)
        tb_layout.setContentsMargins(12, 8, 12, 6)
        tb_layout.setSpacing(6)

        sparkle_icon = QLabel("✦")
        sparkle_icon.setObjectName("AppSparkleIcon")
        title_text = QLabel("Jerry 2.0")
        title_text.setObjectName("AppTitleLabel")

        tb_layout.addWidget(sparkle_icon)
        tb_layout.addWidget(title_text)
        tb_layout.addStretch()

        self.btn_pin = QPushButton("📌")
        self.btn_pin.setProperty("class", "WinControlBtn")
        self.btn_pin.setToolTip("Pin on top")
        self.btn_pin.clicked.connect(self.toggle_pin)

        self.btn_min = QPushButton("─")
        self.btn_min.setProperty("class", "WinControlBtn")
        self.btn_min.setToolTip("Minimize to floating bubble")
        self.btn_min.clicked.connect(self.minimize_to_bubble)

        self.btn_close = QPushButton("✕")
        self.btn_close.setProperty("class", "WinControlBtn")
        self.btn_close.setObjectName("WinCloseBtn")
        self.btn_close.setToolTip("Close")
        self.btn_close.clicked.connect(self.close)

        tb_layout.addWidget(self.btn_pin)
        tb_layout.addWidget(self.btn_min)
        tb_layout.addWidget(self.btn_close)

        container_layout.addWidget(self.titlebar)

        # Stacked Screens
        self.stack = QStackedWidget()

        # Screen 0: No API Key Yet
        self.screen_1 = Screen1NoKey()
        self.screen_1.add_key_clicked.connect(self.goto_add_key)
        self.screen_1.connect_ollama_clicked.connect(self.connect_ollama)
        self.stack.addWidget(self.screen_1)

        # Screen 1: Add API Key (Auto Detect)
        self.screen_2 = Screen2AddKey()
        self.screen_2.back_clicked.connect(lambda: self.stack.setCurrentIndex(0))
        self.screen_2.key_detected.connect(self.goto_detected)
        self.stack.addWidget(self.screen_2)

        # Screen 2: Confirm & Start
        self.screen_3 = Screen3Detected()
        self.screen_3.back_clicked.connect(self.goto_add_key)
        self.screen_3.add_another_key_clicked.connect(self.goto_add_key)
        self.screen_3.start_chatting_clicked.connect(self.goto_chat)
        self.stack.addWidget(self.screen_3)

        # Screen 3: Full Chat Interface
        self.screen_4 = Screen4Chat(session_id=self.current_session_id)
        self.screen_4.open_sessions_requested.connect(self.goto_sessions)
        self.screen_4.open_keys_requested.connect(self.goto_add_key)
        self.screen_4.new_session_requested.connect(self.create_new_session)
        self.stack.addWidget(self.screen_4)

        # Screen 4: Recent Sessions
        self.screen_sessions = ScreenSessions(current_session_id=self.current_session_id)
        self.screen_sessions.back_to_chat.connect(self.goto_chat)
        self.screen_sessions.session_selected.connect(self.on_session_switched)
        self.screen_sessions.new_chat_created.connect(self.on_session_switched)
        self.stack.addWidget(self.screen_sessions)

        container_layout.addWidget(self.stack)
        outer_layout.addWidget(self.container)

    def determine_initial_screen(self):
        if config.is_model_connected():
            self.goto_chat()
        else:
            self.resize(340, 420)
            self.reposition_to_corner()
            self.stack.setCurrentIndex(0)

    def goto_add_key(self):
        self.screen_2.reset()
        self.resize(340, 440)
        self.reposition_to_corner()
        self.stack.setCurrentIndex(1)

    def goto_detected(self, info: dict):
        self.screen_3.set_detected_info(info)
        self.resize(340, 440)
        self.reposition_to_corner()
        self.stack.setCurrentIndex(2)

    def goto_chat(self):
        self.screen_4.refresh_model_button()
        self.screen_4.load_messages()
        # Expand to full chat window
        self.resize(380, 580)
        self.reposition_to_corner()
        self.stack.setCurrentIndex(3)

    def goto_sessions(self):
        self.screen_sessions.refresh_list()
        self.stack.setCurrentIndex(4)

    def create_new_session(self):
        new_id = memory.create_session("New Session")
        self.on_session_switched(new_id)

    def on_session_switched(self, session_id: str):
        self.current_session_id = session_id
        config.set("current_session_id", session_id)
        self.screen_4.session_id = session_id
        self.goto_chat()

    def connect_ollama(self):
        config.set("provider", "ollama")
        config.set_active_model("ollama", "llama3.2")
        self.goto_chat()

    def toggle_pin(self):
        self.is_pinned = not self.is_pinned
        flags = self.windowFlags()
        if self.is_pinned:
            flags |= Qt.WindowStaysOnTopHint
            self.btn_pin.setStyleSheet("color: #a855f7;")
        else:
            flags &= ~Qt.WindowStaysOnTopHint
            self.btn_pin.setStyleSheet("color: #94a3b8;")
        self.setWindowFlags(flags)
        self.show()

    def minimize_to_bubble(self):
        self.hide()
        screen = QApplication.primaryScreen().availableGeometry()
        bx = screen.right() - self.bubble.width() - 24
        by = screen.bottom() - self.bubble.height() - 24
        self.bubble.move(bx, by)
        self.bubble.show()

    def restore_from_bubble(self):
        self.bubble.hide()
        self.show()
        self.raise_()
        self.activateWindow()

    def reposition_to_corner(self):
        screen = QApplication.primaryScreen().availableGeometry()
        margin = 20
        w = self.width()
        h = self.height()
        x = screen.right() - w - margin
        y = screen.bottom() - h - margin
        self.move(x, y)

    def toggle_visibility(self):
        if self.isVisible():
            self.minimize_to_bubble()
        else:
            self.restore_from_bubble()

    # Drag Support on Titlebar
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.titlebar.geometry().contains(event.position().toPoint()):
            self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.LeftButton and not self.drag_position.isNull():
            self.move(event.globalPosition().toPoint() - self.drag_position)
            event.accept()

    def mouseReleaseEvent(self, event):
        self.drag_position = QPoint()
