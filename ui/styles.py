MAIN_STYLESHEET = """
/* Global Base */
QWidget {
    color: #e2e8f0;
    font-family: "Segoe UI Variable Display", "Segoe UI", -apple-system, sans-serif;
    font-size: 13px;
}

/* Master Frameless Container */
#CentralContainer {
    background-color: #0c0d18;
    border: 1px solid rgba(139, 92, 246, 0.25);
    border-radius: 20px;
}

/* Top Window Titlebar */
#TitlebarFrame {
    background-color: transparent;
    padding: 10px 14px 6px 14px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.04);
}

#AppTitleLabel {
    font-size: 14px;
    font-weight: 700;
    color: #ffffff;
    letter-spacing: 0.3px;
}

#AppSparkleIcon {
    font-size: 16px;
    color: #a855f7;
    margin-right: 4px;
}

QPushButton.WinControlBtn {
    background: transparent;
    border: none;
    color: #94a3b8;
    font-size: 13px;
    padding: 3px 6px;
    border-radius: 6px;
}

QPushButton.WinControlBtn:hover {
    background-color: rgba(255, 255, 255, 0.1);
    color: #ffffff;
}

QPushButton.WinControlBtn#WinCloseBtn:hover {
    background-color: #ef4444;
    color: #ffffff;
}

/* ========================================================
   SCREEN 1: NO API KEY YET
   ======================================================== */
#SparkleEmblemContainer {
    min-height: 120px;
}

#LargeSparkleEmblem {
    font-size: 48px;
    color: #c084fc;
}

#NoKeyTitle {
    font-size: 19px;
    font-weight: 700;
    color: #ffffff;
}

#NoKeySubtitle {
    font-size: 12px;
    color: #94a3b8;
}

QPushButton#BtnAddNewKey {
    background-color: #8b5cf6;
    color: #ffffff;
    border: none;
    border-radius: 14px;
    padding: 12px 20px;
    font-size: 13px;
    font-weight: 700;
}

QPushButton#BtnAddNewKey:hover {
    background-color: #7c3aed;
}

QPushButton#BtnConnectOllama {
    background-color: transparent;
    color: #cbd5e1;
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 14px;
    padding: 11px 20px;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#BtnConnectOllama:hover {
    background-color: rgba(255, 255, 255, 0.06);
    border-color: #a855f7;
    color: #ffffff;
}

/* ========================================================
   SCREEN 2: ADD API KEY (AUTO DETECT)
   ======================================================== */
#StepSubHeader {
    font-size: 15px;
    font-weight: 700;
    color: #ffffff;
}

#KeyInputPillFrame {
    background-color: #131422;
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 14px;
    padding: 4px 8px;
}

#KeyInputPillFrame:focus-within {
    border: 1px solid #8b5cf6;
}

QLineEdit#KeyFieldInput {
    background: transparent;
    border: none;
    color: #ffffff;
    font-size: 13px;
    padding: 8px 4px;
}

QPushButton#EyeToggleBtn {
    background: transparent;
    border: none;
    color: #94a3b8;
    font-size: 15px;
    padding: 4px;
}

#DetectingBox {
    background-color: rgba(139, 92, 246, 0.08);
    border: 1px solid rgba(139, 92, 246, 0.2);
    border-radius: 12px;
    padding: 12px;
}

/* ========================================================
   SCREEN 3: CONFIRM & START (DETECTED)
   ======================================================== */
#DetectedCardFrame {
    background-color: #131422;
    border: 1px solid rgba(139, 92, 246, 0.4);
    border-radius: 14px;
    padding: 14px 16px;
}

#DetectedProviderTitle {
    font-size: 15px;
    font-weight: 700;
    color: #ffffff;
}

#DetectedModelSubtitle {
    font-size: 11px;
    color: #94a3b8;
}

#GreenCheckBadge {
    background-color: rgba(34, 197, 94, 0.15);
    border: 1px solid #22c55e;
    color: #22c55e;
    border-radius: 14px;
    min-width: 28px;
    max-width: 28px;
    min-height: 28px;
    max-height: 28px;
    font-size: 14px;
    font-weight: bold;
}

QPushButton#BtnStartChatting {
    background-color: #8b5cf6;
    color: #ffffff;
    border: none;
    border-radius: 14px;
    padding: 12px;
    font-size: 14px;
    font-weight: 700;
}

QPushButton#BtnStartChatting:hover {
    background-color: #7c3aed;
}

QPushButton#BtnAddAnotherKey {
    background-color: transparent;
    color: #94a3b8;
    border: 1px solid rgba(255, 255, 255, 0.1);
    border-radius: 14px;
    padding: 10px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#BtnAddAnotherKey:hover {
    background-color: rgba(255, 255, 255, 0.05);
    color: #ffffff;
}

/* ========================================================
   SCREEN 4: FULL CHAT INTERFACE
   ======================================================== */
#TopNavPillBar {
    background-color: transparent;
    padding: 4px 14px;
}

QPushButton.NavTabPill {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    padding: 5px 12px;
    color: #94a3b8;
    font-size: 12px;
    font-weight: 600;
}

QPushButton.NavTabPill:hover {
    color: #f1f5f9;
    background-color: rgba(255, 255, 255, 0.05);
}

QPushButton.NavTabPill[active="true"] {
    background-color: rgba(139, 92, 246, 0.2);
    border-color: rgba(139, 92, 246, 0.4);
    color: #c084fc;
}

#ModelBarFrame {
    background-color: transparent;
    padding: 4px 14px 6px 14px;
}

QPushButton#ActiveModelPill {
    background-color: #131422;
    border: 1px solid rgba(255, 255, 255, 0.1);
    border-radius: 12px;
    color: #f8fafc;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#ActiveModelPill:hover {
    border-color: #8b5cf6;
}

QPushButton#PlusModelBtn {
    background-color: #131422;
    border: 1px solid rgba(255, 255, 255, 0.1);
    border-radius: 12px;
    color: #94a3b8;
    min-width: 32px;
    max-width: 32px;
    min-height: 32px;
    max-height: 32px;
    font-size: 15px;
    font-weight: bold;
}

QPushButton#PlusModelBtn:hover {
    border-color: #8b5cf6;
    color: #ffffff;
}

/* Chat Messages */
.UserChatBubble {
    background-color: #581c87;
    color: #ffffff;
    border-radius: 16px;
    border-bottom-right-radius: 4px;
    padding: 10px 14px;
    font-size: 13px;
    line-height: 1.45;
}

.AssistantChatContainer {
    background: transparent;
    margin: 4px 0;
}

.AssistantTextLabel {
    color: #f1f5f9;
    font-size: 13px;
    line-height: 1.5;
}

.MsgTimestamp {
    color: #64748b;
    font-size: 10px;
}

/* Action Icons below Assistant message (Copy, Thumbs, etc.) */
QPushButton.MsgActionIcon {
    background: transparent;
    border: none;
    color: #64748b;
    font-size: 12px;
    padding: 3px 5px;
    border-radius: 4px;
}

QPushButton.MsgActionIcon:hover {
    background-color: rgba(255, 255, 255, 0.08);
    color: #e2e8f0;
}

/* Bottom Input Bar */
#BottomPillBar {
    background-color: #131422;
    border: 1px solid rgba(255, 255, 255, 0.1);
    border-radius: 20px;
    padding: 4px 6px 4px 10px;
    margin: 6px 14px 4px 14px;
}

#BottomPillBar:focus-within {
    border: 1px solid #8b5cf6;
}

QTextEdit#ChatInputBox {
    background: transparent;
    border: none;
    color: #f8fafc;
    font-size: 13px;
    padding: 6px 4px;
}

QPushButton#AttachBtn, QPushButton#MicBtn {
    background: transparent;
    border: none;
    color: #94a3b8;
    font-size: 15px;
    padding: 4px 6px;
}

QPushButton#SendArrowBtn {
    background-color: #8b5cf6;
    color: #ffffff;
    border: none;
    border-radius: 16px;
    min-width: 32px;
    max-width: 32px;
    min-height: 32px;
    max-height: 32px;
    font-size: 13px;
    font-weight: bold;
}

QPushButton#SendArrowBtn:hover {
    background-color: #7c3aed;
}

/* Bottom Quick Actions (New Session & Recent Sessions) */
QPushButton.BottomQuickBtn {
    background-color: transparent;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 10px;
    color: #94a3b8;
    padding: 5px 12px;
    font-size: 11px;
    font-weight: 600;
}

QPushButton.BottomQuickBtn:hover {
    background-color: rgba(255, 255, 255, 0.05);
    border-color: rgba(139, 92, 246, 0.3);
    color: #ffffff;
}

/* Floating Minimized Sparkle Circle Badge */
#FloatingMinimizedBadge {
    background-color: #581c87;
    border: 2px solid #a855f7;
    border-radius: 25px;
    min-width: 50px;
    max-width: 50px;
    min-height: 50px;
    max-height: 50px;
}

#FloatingMinimizedBadge:hover {
    background-color: #6b21a8;
    border-color: #c084fc;
}
"""
