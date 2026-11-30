# ⚡ Jerry v-- 2.0 (v1: OS Native Control)

Jerry is an autonomous on-screen desktop agent that stays in the corner of your screen. Instead of just telling you what to do like standard chatbots, **Jerry executes the tasks for you directly on your Windows PC**.

---

## 🌟 Key Innovations

1. **Zero Screenshots (Complete Privacy & Speed):**
   - Jerry **never** captures or uploads screenshots of your desktop.
   - It perceives the desktop natively via the **Windows UI Automation (UIA) Tree** and Win32 APIs, reading button names, input fields, coordinates, and window states in milliseconds.
2. **ChatGPT in Your Screen Corner:**
   - Always-on-top, frameless glassmorphic HUD in the corner of your screen.
   - Press **`Ctrl+Space`** anytime to summon or toggle Jerry.
3. **Multi-Session Conversation Threads:**
   - Keep separate chat sessions and context just like ChatGPT.
   - Switch, create, rename, or delete sessions locally with instant SQLite persistence.
4. **Bring Your Own Key (BYOK) + 100% Local (Ollama):**
   - **Local AI:** Connect to Ollama (`localhost:11434`) running Llama 3.2, Qwen 2.5, Mistral, etc.
   - **Cloud BYOK:** Connect to OpenAI (GPT-4o), Google Gemini (Flash), or Groq (Llama 3.3).
5. **Real "Hands" for Windows:**
   - Native keystroke typing with Unicode support.
   - Native mouse clicking by element name or exact coordinates.
   - Full PowerShell & system automation execution.
   - Window management (focus, minimize, maximize, restore, close).

---

## 🚀 Quick Start

### 1. Requirements
Ensure Python 3.10+ is installed on Windows. The required dependencies are:
```bash
pip install -r requirements.txt
```

### 2. Launch Jerry
Run the main script:
```bash
python run_jerry.py
```
Jerry will appear in the bottom-right corner of your desktop.

---

## 🎮 How to Use Jerry

1. **Summon / Focus:**
   - Press **`Ctrl + Space`** from any application to bring Jerry into focus.
2. **Give a Task:**
   - *"Open Notepad and write tomorrow's daily checklist."*
   - *"Check my disk space and list running processes consuming the most RAM."*
   - *"Create a folder called 'TestProjects' on my Desktop and create a hello.py inside."*
   - *"Bring Google Chrome to the front."*
3. **Sessions (💬 button):**
   - Click the chat icon in the header to view previous conversation sessions or start a new one.
4. **Settings (⚙️ button):**
   - Switch between **Ollama**, **OpenAI**, **Gemini**, or **Groq**.
   - Paste your API key or configure your Ollama URL.
   - Choose which corner of your screen Jerry should dock to.
5. **Minimize (─ button):**
   - Collapses Jerry into a tiny discreet corner pill.

---

## 📂 Project Architecture

```
Jerr v-- 2.0/
├── config.py                 # Configuration manager (BYOK keys, providers, corners)
├── run_jerry.py              # Application entrypoint & hotkey listener
├── requirements.txt          # Python dependencies
├── core/
│   ├── perception.py         # Windows UIA element tree reader (NO screenshots)
│   ├── actions.py            # Win32 SendInput mouse & keyboard automation
│   ├── shell.py              # PowerShell executor with output & timeout handling
│   ├── tools.py              # Callable tool catalog & execution dispatcher
│   ├── memory.py             # SQLite multi-session chat persistence
│   └── agent.py              # ReAct autonomous execution loop
└── ui/
    ├── corner_widget.py      # Frameless floating corner HUD
    ├── styles.py             # Dark mode glassmorphic styling
    ├── session_drawer.py     # Session switcher dialog
    ├── settings_dialog.py    # BYOK / Ollama settings modal
    └── hotkey.py             # Global keyboard hook (Ctrl+Space)
```
