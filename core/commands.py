"""
Shared slash-command router for Jerry 2.0.

Handles all /command input consistently across CLI (jerry.py) and GUI
(ui/screen_chat.py, ui/screen_4_chat.py) BEFORE any LLM or desktop
automation is invoked.

Contract
--------
- route(text) returns a CommandResult.
- If handled=True, the caller must NOT pass the text to the LLM or
  tool_dispatcher.
- If handled=False, the input was not a slash-command; the caller
  should proceed normally.
- Unknown /... inputs are ALWAYS handled=True with error=True so they
  never silently reach the LLM.
- No live network calls, no desktop actions, no file I/O beyond
  config reads/writes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# Import config at module level so tests can patch 'core.commands.config'.
# The deferred-import pattern inside functions is kept as a fallback for
# circular-import safety during early bootstrap, but the module-level name
# is what allows clean unit-test isolation via patch().
from config import config


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------

@dataclass
class CommandResult:
    """Structured result returned by route()."""
    handled: bool          # True  → caller must NOT forward to LLM
    response: str = ""     # Human-readable confirmation / help text
    error: bool = False    # True  → response is an error message
    provider: Optional[str] = None   # Provider set/confirmed, or None
    model: Optional[str] = None      # Model set/confirmed, or None


# ---------------------------------------------------------------------------
# Provider registry
# ---------------------------------------------------------------------------

#: Canonical provider identifiers.
KNOWN_PROVIDERS = frozenset({
    "gemini", "groq", "openai", "openrouter", "ollama", "anthropic",
})

#: Provider short-aliases that map to a canonical provider name.
#: Keys are the /command suffix (without the leading /).
PROVIDER_ALIASES: dict[str, str] = {
    "gemini": "gemini",
    "groq": "groq",
    "openai": "openai",
    "openrouter": "openrouter",
    "ollama": "ollama",
}

#: Human-readable display names.
PROVIDER_DISPLAY: dict[str, str] = {
    "gemini": "Google Gemini",
    "groq": "Groq",
    "openai": "OpenAI",
    "openrouter": "OpenRouter",
    "ollama": "Ollama (Local)",
    "anthropic": "Anthropic",
}

#: Commands that are definitively known and handled (or intentionally
#: forwarded to the LLM as normal text — which is none; all /commands
#: must be in this set or they error out).
KNOWN_COMMANDS = frozenset({
    # Session management
    "new", "sessions",
    # Introspection
    "screen", "help", "clear",
    # Model / provider selection
    "model", "provider",
    # Provider shortcuts
    "gemini", "groq", "openai", "openrouter", "ollama",
    # Model discovery
    "free-models", "openrouter-models", "gemini-models",
})


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _parse_command(text: str):
    """
    Parses a slash-command string.

    Returns (cmd_name, rest) where cmd_name is lowercase (e.g. "provider")
    and rest is the remaining argument string (stripped, possibly empty).
    Returns (None, text) if the input is not a slash-command.
    """
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None, stripped
    # Split on first whitespace
    parts = stripped[1:].split(None, 1)
    cmd = parts[0].lower() if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    return cmd, rest


def _switch_provider(provider: str, model: Optional[str] = None) -> CommandResult:
    """
    Deterministically switches the active provider (and optionally model)
    via config, then returns a success CommandResult.

    Never touches .env, API keys, or any live service.
    """
    if provider not in KNOWN_PROVIDERS:
        return CommandResult(
            handled=True,
            error=True,
            response=(
                f"Unknown provider '{provider}'. "
                f"Supported: {', '.join(sorted(KNOWN_PROVIDERS))}."
            ),
        )

    config.set("provider", provider)

    if model:
        # Validate model is a non-empty string; we do not validate against a
        # live API catalogue here (that would require a network call).
        model_clean = model.strip()
        if not model_clean:
            return CommandResult(
                handled=True,
                error=True,
                response="Model name must not be empty.",
            )
        config.set_active_model(provider, model_clean)
        active_model = model_clean
    else:
        active_model = config.get_active_model()

    display = PROVIDER_DISPLAY.get(provider, provider.upper())
    return CommandResult(
        handled=True,
        error=False,
        response=f"✓ Provider set to {display}  |  Model: {active_model}",
        provider=provider,
        model=active_model,
    )


# ---------------------------------------------------------------------------
# Public router
# ---------------------------------------------------------------------------

def route(text: str) -> CommandResult:
    """
    Inspect *text* and handle it if it is a slash-command.

    Returns a CommandResult whose ``handled`` field tells the caller
    whether the input was consumed.

    - Commands that require GUI/CLI side-effects (e.g. /new, /clear,
      /sessions, /screen) return handled=True with response set to a
      sentinel or message; the caller is responsible for performing the
      actual side-effect (creating a session, clearing the screen, etc.)
      using the response as a human-readable confirmation.
    - Provider-switching commands (/provider, /gemini, /groq, …) write to
      config directly and return the new active state.
    - Unknown /... inputs always return handled=True with error=True.
    - Inputs that do not start with "/" return handled=False immediately.
    """
    stripped = text.strip()

    # Not a slash-command at all — pass through to LLM.
    if not stripped.startswith("/"):
        return CommandResult(handled=False)

    cmd, rest = _parse_command(stripped)

    if not cmd:
        # Bare "/" with nothing after it.
        return CommandResult(
            handled=True,
            error=True,
            response="Empty command. Type /help for available commands.",
        )

    # ------------------------------------------------------------------
    # Reject unknown commands immediately — never reach LLM.
    # ------------------------------------------------------------------
    if cmd not in KNOWN_COMMANDS:
        return CommandResult(
            handled=True,
            error=True,
            response=(
                f"Unknown command '/{cmd}'. "
                "Type /help for a list of available commands."
            ),
        )

    # ------------------------------------------------------------------
    # /new — caller must create a new session and reset state
    # ------------------------------------------------------------------
    if cmd == "new":
        return CommandResult(
            handled=True,
            response="__new_session__",   # sentinel for caller
        )

    # ------------------------------------------------------------------
    # /sessions — caller must list sessions
    # ------------------------------------------------------------------
    if cmd == "sessions":
        return CommandResult(
            handled=True,
            response="__list_sessions__",
        )

    # ------------------------------------------------------------------
    # /screen — caller must fetch and display screen state
    # ------------------------------------------------------------------
    if cmd == "screen":
        return CommandResult(
            handled=True,
            response="__show_screen__",
        )

    # ------------------------------------------------------------------
    # /clear — caller must clear display
    # ------------------------------------------------------------------
    if cmd == "clear":
        return CommandResult(
            handled=True,
            response="__clear_screen__",
        )

    # ------------------------------------------------------------------
    # /help
    # ------------------------------------------------------------------
    if cmd == "help":
        help_text = (
            "Available commands:\n"
            "  /new                   — Start a fresh isolated session\n"
            "  /sessions              — List recent sessions\n"
            "  /screen                — Show current screen perception state\n"
            "  /model [<id>]          — Show or set active model\n"
            "  /provider [<name>]     — Show or set active provider\n"
            "  /gemini [<model>]      — Switch to Google Gemini (optional model)\n"
            "  /groq [<model>]        — Switch to Groq (optional model)\n"
            "  /openai [<model>]      — Switch to OpenAI (optional model)\n"
            "  /openrouter [<model>]  — Switch to OpenRouter (optional model)\n"
            "  /ollama [<model>]      — Switch to Ollama local (optional model)\n"
            "  /gemini-models         — List supported Gemini models\n"
            "  /free-models           — List free OpenRouter models\n"
            "  /clear                 — Clear the display\n"
            "  /help                  — Show this message\n"
            "  exit / quit            — Exit Jerry (CLI only)"
        )
        return CommandResult(handled=True, response=help_text)

    # ------------------------------------------------------------------
    # /model [<id>]
    # ------------------------------------------------------------------
    if cmd == "model":
        if rest:
            active_prov = config.get("provider", "groq")
            config.set_active_model(active_prov, rest)
            return CommandResult(
                handled=True,
                response=f"✓ Active model for {active_prov.upper()} set to: {rest}",
                provider=active_prov,
                model=rest,
            )
        else:
            active_prov = config.get("provider", "groq")
            curr_model = config.get_active_model()
            return CommandResult(
                handled=True,
                response=f"Active provider: {active_prov.upper()}  |  Active model: {curr_model}",
                provider=active_prov,
                model=curr_model,
            )

    # ------------------------------------------------------------------
    # /provider [<name>]
    # ------------------------------------------------------------------
    if cmd == "provider":
        if rest:
            new_p = rest.lower()
            return _switch_provider(new_p)
        else:
            curr_p = config.get("provider", "groq")
            curr_m = config.get_active_model()
            display = PROVIDER_DISPLAY.get(curr_p, curr_p.upper())
            return CommandResult(
                handled=True,
                response=f"Active provider: {display}  |  Model: {curr_m}",
                provider=curr_p,
                model=curr_m,
            )

    # ------------------------------------------------------------------
    # Provider shortcut aliases: /gemini, /groq, /openai, /openrouter, /ollama
    # ------------------------------------------------------------------
    if cmd in PROVIDER_ALIASES:
        canonical = PROVIDER_ALIASES[cmd]
        # Optional model argument follows the alias
        return _switch_provider(canonical, model=rest or None)

    # ------------------------------------------------------------------
    # Model-discovery commands — handled but require a network call which
    # the caller performs; we return a sentinel so the caller knows what
    # to do without this module touching the network.
    # ------------------------------------------------------------------
    if cmd in ("free-models", "openrouter-models"):
        return CommandResult(
            handled=True,
            response="__list_free_models__",
        )

    if cmd == "gemini-models":
        return CommandResult(
            handled=True,
            response="__list_gemini_models__",
        )

    # Unreachable: all KNOWN_COMMANDS are handled above.
    return CommandResult(  # pragma: no cover
        handled=True,
        error=True,
        response=f"Internal error: unhandled known command '/{cmd}'.",
    )
