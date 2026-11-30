import time
from datetime import datetime
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QFrame, QMenu, QInputDialog, QMessageBox
)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor
from core.memory import memory

def format_relative_timestamp(ts: float) -> str:
    now = datetime.now()
    dt = datetime.fromtimestamp(ts)
    
    diff_days = (now.date() - dt.date()).days
    time_str = dt.strftime("%I:%M %p").lstrip("0")
    
    if diff_days == 0:
        return f"Today, {time_str}"
    elif diff_days == 1:
        return f"Yesterday, {time_str}"
    elif diff_days < 7:
        return f"{dt.strftime('%a')}, {time_str}"
    else:
        return dt.strftime("%b %d, %Y")


class SessionItemCard(QFrame):
    clicked = Signal(str)
    star_toggled = Signal(str)
    session_deleted = Signal(str)
    session_renamed = Signal(str)

    def __init__(self, session_data: dict, is_active: bool = False, parent=None):
        super().__init__(parent)
        self.session_id = session_data["id"]
        self.title_text = session_data["title"]
        self.is_starred = bool(session_data.get("starred", 0))
        self.setProperty("class", "SessionItemCard")
        self.setCursor(QCursor(Qt.PointingHandCursor))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)

        # Chat Icon
        icon_lbl = QLabel("💬")
        icon_lbl.setStyleSheet("font-size: 15px; color: #a5b4fc;")
        layout.addWidget(icon_lbl)

        # Title & Timestamp
        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)

        self.lbl_title = QLabel(self.title_text)
        self.lbl_title.setProperty("class", "SessionCardTitle")
        if is_active:
            self.lbl_title.setStyleSheet("color: #a78bfa; font-weight: bold;")

        ts = session_data.get("updated_at") or session_data.get("created_at") or time.time()
        self.lbl_time = QLabel(format_relative_timestamp(ts))
        self.lbl_time.setProperty("class", "SessionCardTime")

        text_layout.addWidget(self.lbl_title)
        text_layout.addWidget(self.lbl_time)
        layout.addLayout(text_layout)

        layout.addStretch()

        # Star Button
        self.btn_star = QPushButton("★" if self.is_starred else "☆")
        self.btn_star.setProperty("class", "CardStarBtn")
        self.btn_star.setProperty("starred", "true" if self.is_starred else "false")
        self.btn_star.setToolTip("Star session")
        self.btn_star.clicked.connect(self.on_star_clicked)
        layout.addWidget(self.btn_star)

        # Three-dot menu button
        self.btn_menu = QPushButton("⋮")
        self.btn_menu.setProperty("class", "CardMenuBtn")
        self.btn_menu.setToolTip("Options")
        self.btn_menu.clicked.connect(self.show_context_menu)
        layout.addWidget(self.btn_menu)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.session_id)
            event.accept()
        else:
            super().mousePressEvent(event)

    def on_star_clicked(self):
        new_starred = memory.toggle_star(self.session_id)
        self.is_starred = new_starred
        self.btn_star.setText("★" if new_starred else "☆")
        self.btn_star.setProperty("starred", "true" if new_starred else "false")
        self.btn_star.setStyle(self.btn_star.style())
        self.star_toggled.emit(self.session_id)

    def show_context_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #1a1c29;
                border: 1px solid #32364c;
                border-radius: 8px;
                padding: 4px;
                color: #e2e8f0;
            }
            QMenu::item {
                padding: 6px 16px;
                border-radius: 4px;
            }
            QMenu::item:selected {
                background-color: #7c3aed;
                color: #ffffff;
            }
        """)
        rename_act = menu.addAction("✏️ Rename")
        delete_act = menu.addAction("🗑️ Delete")

        action = menu.exec(QCursor.pos())
        if action == rename_act:
            new_title, ok = QInputDialog.getText(self, "Rename Session", "New title:", text=self.title_text)
            if ok and new_title.strip():
                memory.rename_session(self.session_id, new_title.strip())
                self.lbl_title.setText(new_title.strip())
                self.session_renamed.emit(self.session_id)
        elif action == delete_act:
            if self.session_id == "default":
                QMessageBox.information(self, "Notice", "The default session cannot be deleted.")
                return
            reply = QMessageBox.question(
                self, "Delete Session", f"Delete '{self.title_text}'?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if reply == QMessageBox.Yes:
                memory.delete_session(self.session_id)
                self.session_deleted.emit(self.session_id)


class ScreenSessions(QWidget):
    back_to_chat = Signal()
    session_selected = Signal(str)
    new_chat_created = Signal(str)

    def __init__(self, current_session_id: str = "default", parent=None):
        super().__init__(parent)
        self.current_session_id = current_session_id
        self.active_filter = "All"
        self._init_ui()
        self.refresh_list()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(10)

        # 1. Header (← Recent Sessions   + New Chat)
        head_layout = QHBoxLayout()
        head_layout.setSpacing(6)

        self.btn_back = QPushButton("←")
        self.btn_back.setObjectName("BackToChatBtn")
        self.btn_back.setToolTip("Back to chat")
        self.btn_back.clicked.connect(self.back_to_chat.emit)
        head_layout.addWidget(self.btn_back)

        title_lbl = QLabel("Recent Sessions")
        title_lbl.setObjectName("RecentSessionsTitle")
        head_layout.addWidget(title_lbl)

        head_layout.addStretch()

        self.btn_new = QPushButton("+ New Chat")
        self.btn_new.setObjectName("NewChatPillBtn")
        self.btn_new.clicked.connect(self.on_new_chat)
        head_layout.addWidget(self.btn_new)

        layout.addLayout(head_layout)

        # 2. Search Input
        self.search_input = QLineEdit()
        self.search_input.setObjectName("SessionSearchInput")
        self.search_input.setPlaceholderText("🔍 Search sessions...")
        self.search_input.textChanged.connect(self.refresh_list)
        layout.addWidget(self.search_input)

        # 3. Filter Tab Pills (All, Today, This Week, This Month, Starred)
        tabs_layout = QHBoxLayout()
        tabs_layout.setSpacing(6)
        self.tab_buttons = {}
        for tab_name in ["All", "Today", "This Week", "This Month", "⭐ Starred"]:
            btn = QPushButton(tab_name)
            btn.setProperty("class", "FilterTabPill")
            btn.setProperty("active", "true" if tab_name == "All" else "false")
            btn.clicked.connect(lambda _, t=tab_name: self.set_filter(t))
            tabs_layout.addWidget(btn)
            self.tab_buttons[tab_name] = btn
        tabs_layout.addStretch()
        layout.addLayout(tabs_layout)

        # 4. Scrollable List of Sessions
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(6)
        self.list_layout.addStretch()

        self.scroll.setWidget(self.list_container)
        layout.addWidget(self.scroll)

    def set_filter(self, filter_name: str):
        self.active_filter = filter_name
        for name, btn in self.tab_buttons.items():
            is_active = (name == filter_name)
            btn.setProperty("active", "true" if is_active else "false")
            btn.setStyle(btn.style())
        self.refresh_list()

    def refresh_list(self):
        # Clear items
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        query = self.search_input.text().strip().lower()
        sessions = memory.list_sessions()
        now = datetime.now()

        for s in sessions:
            # Query match
            if query and (query not in s["title"].lower()):
                continue

            # Tab filter
            ts = s.get("updated_at") or s.get("created_at") or time.time()
            dt = datetime.fromtimestamp(ts)
            diff_days = (now.date() - dt.date()).days

            if self.active_filter == "Today" and diff_days != 0:
                continue
            elif self.active_filter == "This Week" and diff_days > 7:
                continue
            elif self.active_filter == "This Month" and diff_days > 30:
                continue
            elif self.active_filter == "⭐ Starred" and not s.get("starred", 0):
                continue

            # Create card
            is_active = (s["id"] == self.current_session_id)
            card = SessionItemCard(s, is_active=is_active)
            card.clicked.connect(self.on_select_session)
            card.session_deleted.connect(self.refresh_list)
            card.session_renamed.connect(self.refresh_list)
            card.star_toggled.connect(lambda _: self.refresh_list() if self.active_filter == "⭐ Starred" else None)

            self.list_layout.insertWidget(self.list_layout.count() - 1, card)

    def on_new_chat(self):
        new_id = memory.create_session("New Chat")
        self.current_session_id = new_id
        self.new_chat_created.emit(new_id)

    def on_select_session(self, session_id: str):
        self.current_session_id = session_id
        self.session_selected.emit(session_id)
