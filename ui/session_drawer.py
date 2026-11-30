from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QListWidgetItem, QInputDialog, QMessageBox, QWidget
)
from PySide6.QtCore import Qt, Signal
from core.memory import memory
from ui.styles import DIALOG_STYLESHEET

class SessionDialog(QDialog):
    session_changed = Signal(str)

    def __init__(self, current_session_id: str, parent=None):
        super().__init__(parent)
        self.current_session_id = current_session_id
        self.setWindowTitle("Jerry Chat Sessions")
        self.resize(360, 440)
        self.setStyleSheet(DIALOG_STYLESHEET)
        self.setWindowFlags(self.windowFlags() | Qt.FramelessWindowHint)
        self._init_ui()
        self.refresh_sessions()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        # Header
        head_layout = QHBoxLayout()
        title = QLabel("💬 Conversations")
        title.setStyleSheet("font-size: 15px; font-weight: 700; color: #f8fafc;")
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(24, 24)
        close_btn.setStyleSheet("background: transparent; color: #94a3b8; border: none; font-size: 13px;")
        close_btn.clicked.connect(self.close)
        head_layout.addWidget(title)
        head_layout.addStretch()
        head_layout.addWidget(close_btn)
        layout.addLayout(head_layout)

        # New Chat Button
        self.new_btn = QPushButton("➕ Start New Chat")
        self.new_btn.setProperty("class", "ActionBtn")
        self.new_btn.clicked.connect(self.on_new_chat)
        layout.addWidget(self.new_btn)

        # Sessions List
        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet("""
            QListWidget {
                background-color: #1a1c24;
                border: 1px solid #282c37;
                border-radius: 10px;
                padding: 4px;
            }
            QListWidget::item {
                padding: 10px;
                border-radius: 8px;
                margin: 2px 0;
                color: #e2e8f0;
            }
            QListWidget::item:selected {
                background-color: #312e81;
                color: #ffffff;
            }
            QListWidget::item:hover {
                background-color: #262a36;
            }
        """)
        self.list_widget.itemDoubleClicked.connect(self.on_select_session)
        layout.addWidget(self.list_widget)

        # Action Buttons (Switch, Rename, Delete)
        btn_layout = QHBoxLayout()
        self.select_btn = QPushButton("Open")
        self.select_btn.setProperty("class", "ActionBtn")
        self.select_btn.clicked.connect(self.on_select_session)

        self.rename_btn = QPushButton("Rename")
        self.rename_btn.setProperty("class", "SecondaryBtn")
        self.rename_btn.clicked.connect(self.on_rename_session)

        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("class", "SecondaryBtn")
        self.delete_btn.setStyleSheet("color: #f87171;")
        self.delete_btn.clicked.connect(self.on_delete_session)

        btn_layout.addWidget(self.select_btn)
        btn_layout.addWidget(self.rename_btn)
        btn_layout.addWidget(self.delete_btn)
        layout.addLayout(btn_layout)

    def refresh_sessions(self):
        self.list_widget.clear()
        sessions = memory.list_sessions()
        for s in sessions:
            prefix = "⭐ " if s["id"] == self.current_session_id else "• "
            item = QListWidgetItem(f"{prefix}{s['title']}")
            item.setData(Qt.UserRole, s["id"])
            if s["id"] == self.current_session_id:
                item.setSelected(True)
            self.list_widget.addItem(item)

    def on_new_chat(self):
        new_id = memory.create_session("New Chat")
        self.current_session_id = new_id
        self.session_changed.emit(new_id)
        self.close()

    def on_select_session(self):
        item = self.list_widget.currentItem()
        if item:
            s_id = item.data(Qt.UserRole)
            self.current_session_id = s_id
            self.session_changed.emit(s_id)
            self.close()

    def on_rename_session(self):
        item = self.list_widget.currentItem()
        if not item:
            return
        s_id = item.data(Qt.UserRole)
        sess = memory.get_session(s_id)
        if not sess:
            return
        new_title, ok = QInputDialog.getText(self, "Rename Chat", "New title:", text=sess["title"])
        if ok and new_title.strip():
            memory.rename_session(s_id, new_title.strip())
            self.refresh_sessions()

    def on_delete_session(self):
        item = self.list_widget.currentItem()
        if not item:
            return
        s_id = item.data(Qt.UserRole)
        if s_id == "default":
            QMessageBox.information(self, "Notice", "The default session cannot be deleted, but messages can be cleared.")
            return

        reply = QMessageBox.question(
            self, "Delete Chat", "Are you sure you want to delete this chat session?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if reply == QMessageBox.Yes:
            memory.delete_session(s_id)
            if self.current_session_id == s_id:
                self.current_session_id = "default"
                self.session_changed.emit("default")
            self.refresh_sessions()
