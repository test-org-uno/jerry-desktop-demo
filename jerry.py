import sys
import os
import json
import time

# Ensure project root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.prompt import Prompt
from rich.theme import Theme

from config import config, discover_openrouter_free_models, test_openrouter_connection, get_supported_gemini_models
from core.memory import memory
from core.agent import agent
from core.perception import perception
from core.tools import tool_dispatcher
from core.commands import route as route_command

custom_theme = Theme({
    "info": "dim cyan",
    "warning": "yellow",
    "error": "bold red",
    "success": "bold green",
    "thought": "dim white",
    "tool": "bold magenta"
})

console = Console(theme=custom_theme)

BANNER = """
[bold purple]     ██╗███████╗██████╗ ██████╗ ██╗   ██╗[/]
[bold purple]     ██║██╔════╝██╔══██╗██╔══██╗╚██╗ ██╔╝[/]
[bold purple]     ██║█████╗  ██████╔╝██████╔╝ ╚████╔╝ [/]
[bold purple]██   ██║██╔══╝  ██╔══██╗██╔══██╗  ╚██╔╝  [/]
[bold purple]╚█████╔╝███████╗██║  ██║██║  ██║   ██║   [/]  [bold cyan]v2.0 Terminal Autopilot[/]
"""

def print_header(session_id: str):
    console.print(BANNER)
    prov = config.get("provider", "groq")
    model = config.get_active_model()
    
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold cyan")
    table.add_column(style="white")
    table.add_row("🧠 Model:", f"{prov.upper()} • {model}")
    table.add_row("👀 Perception:", "Windows UI Automation (Zero Screenshots)")
    table.add_row("💬 Session:", f"{session_id} (Type /new to start fresh)")
    table.add_row("💡 Tips:", "Ask Jerry to do any OS task (e.g. 'Open Notepad and write standup notes')")
    
    console.print(Panel(table, border_style="purple", title="[bold white]Active Desktop Agent[/]"))

def run_agent_loop(session_id: str, prompt_text: str):
    console.print(f"\n[bold purple]⚡ Jerry is working...[/]")
    try:
        for event in agent.run_turn(session_id, prompt_text):
            ev_type = event.get("type")
            
            if ev_type == "status":
                console.print(f"[dim]◌ {event.get('message')}[/]")
            elif ev_type == "thought":
                # Internal reasoning and planning text must never be displayed to the user
                pass
            elif ev_type == "tool_start":
                name = event.get("name")
                args_str = json.dumps(event.get("args", {}), ensure_ascii=False)
                if len(args_str) > 120:
                    args_str = args_str[:115] + "..."
                console.print(f"⚙️  [bold magenta]{name}[/] [dim]({args_str})[/]")
            elif ev_type == "verification":
                target = event.get("target", "Action")
                passed = event.get("passed", True)
                evidence = event.get("evidence", "")
                if passed:
                    console.print(f"  🔍 [bold yellow]Verification:[/] {target} ➔ [bold green]✓ PASSED[/] [dim]({evidence})[/]")
                else:
                    console.print(f"  🔍 [bold yellow]Verification:[/] {target} ➔ [bold red]✗ FAILED[/] [dim]({evidence})[/]")
            elif ev_type == "tool_result":
                name = event.get("name")
                res = event.get("result", {})
                res_str = json.dumps(res, ensure_ascii=False) if isinstance(res, dict) else str(res)
                if len(res_str) > 150:
                    res_str = res_str[:145] + "... [truncated]"
                console.print(f"✓  [green]Result:[/] [dim]{res_str}[/]")
            elif ev_type == "assistant_message":
                msg = event.get("content", "")
                console.print(Panel(msg, border_style="green", title="[bold green]Jerry[/]"))
            elif ev_type == "error":
                console.print(f"[bold red]⚠️ Error:[/] {event.get('message')}")
    except Exception as e:
        console.print(f"[bold red]Unexpected Error:[/] {e}")

def read_terminal_prompt() -> str:
    """
    Reads a complete prompt from the terminal with full support for:
    - Single-line interactive commands (/new, /clear, exit, etc.)
    - Pasted multiline text blocks (drained cleanly without splitting into separate tasks)
    - Explicit multiline entry using triple quotes (\"\"\")
    """
    try:
        console.print("\n[bold purple]jerry[/] [dim]>[/] ", end="")
        sys.stdout.flush()

        first_line = sys.stdin.readline()
        if not first_line:
            return ""

        line_stripped = first_line.rstrip("\r\n")

        # Explicit multiline mode with triple quotes
        if line_stripped.startswith('"""') or line_stripped.startswith("'''"):
            marker = line_stripped[:3]
            body = [line_stripped[3:]]
            if not (line_stripped.endswith(marker) and len(line_stripped) > 3):
                while True:
                    console.print("[dim]... [/]", end="")
                    sys.stdout.flush()
                    nxt = sys.stdin.readline()
                    if not nxt:
                        break
                    nxt_strip = nxt.rstrip("\r\n")
                    if nxt_strip.endswith(marker):
                        body.append(nxt_strip[:-3])
                        break
                    body.append(nxt_strip)
                return "\n".join(body).strip()
            else:
                return line_stripped[3:-3].strip()

        # Check for pasted multiline input via OS console buffer
        lines = [line_stripped]
        try:
            import msvcrt
            time.sleep(0.035)  # brief pause for terminal paste buffer
            while msvcrt.kbhit():
                more = sys.stdin.readline()
                if more is not None:
                    lines.append(more.rstrip("\r\n"))
                    time.sleep(0.015)
                else:
                    break
        except ImportError:
            pass

        return "\n".join(lines).strip()
    except (KeyboardInterrupt, EOFError):
        raise

def main():
    session_id = config.get("current_session_id", "terminal-default")
    print_header(session_id)

    # Check if a command was passed via CLI args: python jerry.py "do something"
    if len(sys.argv) > 1:
        initial_prompt = " ".join(sys.argv[1:])
        console.print(f"[bold white]Task:[/] {initial_prompt}")
        run_agent_loop(session_id, initial_prompt)
        return

    while True:
        try:
            user_input = read_terminal_prompt()
            if not user_input:
                continue

            if user_input.lower() in ("exit", "quit", "q"):
                console.print("[dim]Goodbye![/]")
                break

            # ----------------------------------------------------------------
            # Slash-command routing — handled BEFORE the LLM.
            # Unknown /... commands are rejected here and never reach the LLM.
            # ----------------------------------------------------------------
            cmd_result = route_command(user_input)
            if cmd_result.handled:
                resp = cmd_result.response

                if cmd_result.error:
                    console.print(f"[bold red]⚠ {resp}[/]")

                elif resp == "__new_session__":
                    session_id = memory.create_session("Terminal Session")
                    config.set("current_session_id", session_id)
                    tool_dispatcher.reset_typing_history()
                    console.print(Panel(
                        f"[bold green]✓ New Isolated Session Started:[/] [white]{session_id}[/]\n"
                        f"[dim]All historical tasks, goals, and typing states cleared. Task context is completely clean.[/]",
                        border_style="green",
                        title="[bold white]Clean Context[/]"
                    ))

                elif resp == "__list_sessions__":
                    sessions = memory.list_sessions()
                    console.print("[bold cyan]Recent Sessions:[/]")
                    for s in sessions[:10]:
                        marker = "⭐ " if s["id"] == session_id else "  "
                        console.print(f"{marker}[bold]{s['id']}[/]: {s['title']}")

                elif resp == "__show_screen__":
                    state = perception.get_system_status()
                    console.print(Panel(json.dumps(state, indent=2), title="Screen Perception State"))

                elif resp == "__clear_screen__":
                    os.system("cls" if os.name == "nt" else "clear")
                    print_header(session_id)

                elif resp == "__list_free_models__":
                    console.print("[bold cyan]Fetching active free tool-supporting models from OpenRouter...[/]")
                    models_list = discover_openrouter_free_models(support_tools_only=True)
                    table = Table(title="OpenRouter Free Models (Tool-Calling Enabled)", border_style="cyan")
                    table.add_column("Model ID", style="bold green")
                    table.add_column("Context Window", style="yellow")
                    table.add_column("Supports Tools", style="magenta")
                    for m in models_list:
                        ctx = f"{m.get('context_length', 0):,} tokens" if m.get('context_length') else "N/A"
                        table.add_row(m["id"], ctx, "✓ Yes" if m.get("supports_tools") else "No")
                    console.print(table)
                    console.print("[dim]Use /model <id> to switch to any model.[/]")

                elif resp == "__list_gemini_models__":
                    models_list = get_supported_gemini_models()
                    table = Table(title="Google Gemini & Gemma Models (Gemini API)", border_style="cyan")
                    table.add_column("Model ID", style="bold green")
                    table.add_column("Name", style="yellow")
                    table.add_column("Supports Tools", style="magenta")
                    for m in models_list:
                        table.add_row(m["id"], m.get("name", ""), "✓ Yes" if m.get("supports_tools") else "No")
                    console.print(table)
                    console.print("[dim]Use /gemini <model> to switch to any model.[/]")

                else:
                    # Generic text response (help, provider switch confirmation, etc.)
                    console.print(f"[bold cyan]{resp}[/]")
                    # Refresh header model line after any provider/model change
                    if cmd_result.provider:
                        prov = config.get("provider", "groq")
                        model = config.get_active_model()
                        console.print(f"[dim]Provider: {prov.upper()} • {model}[/]")

                continue

            # Not a slash-command — forward to agent.
            run_agent_loop(session_id, user_input)

        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]Interrupted. Type exit to quit.[/]")
            break

if __name__ == "__main__":
    main()
