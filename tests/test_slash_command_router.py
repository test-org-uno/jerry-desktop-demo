"""
Stage 3 — Shared Slash-Command Router tests.

All tests are mocked; zero live network calls, desktop actions, or
config file mutations on the user's machine.

Invariants verified:
- /gemini and /groq switch provider without touching any desktop tools.
- /gemini <model> sets both provider and model atomically.
- Unknown /foobar is rejected; LLM and tool_dispatcher are never invoked.
- Existing commands (/new, /sessions, /screen, /model, /help, /clear,
  /free-models, /gemini-models, /provider) return handled=True with the
  correct sentinel or text.
- Non-slash inputs return handled=False.
- GUI and CLI route consistently through the same router.
- Provider switching updates config deterministically without touching .env.
- Safety controls: route() never calls tool_dispatcher.execute or agent.run_turn.
"""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch, call

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.commands import (
    KNOWN_COMMANDS,
    KNOWN_PROVIDERS,
    PROVIDER_ALIASES,
    CommandResult,
    route,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_config(provider="groq", model="openai/gpt-oss-120b"):
    """Returns a mock ConfigManager-like object."""
    cfg = MagicMock()
    state = {"provider": provider}
    models = {provider: model}

    def _get(key, default=None):
        return state.get(key, default)

    def _set(key, value):
        state[key] = value

    def _get_active_model():
        prov = state.get("provider", "groq")
        return models.get(prov, "openai/gpt-oss-120b")

    def _set_active_model(prov, mdl):
        models[prov] = mdl
        state["_last_model_set"] = (prov, mdl)

    cfg.get.side_effect = _get
    cfg.set.side_effect = _set
    cfg.get_active_model.side_effect = _get_active_model
    cfg.set_active_model.side_effect = _set_active_model
    cfg._state = state
    cfg._models = models
    return cfg


class TestSlashCommandRouter(unittest.TestCase):
    """Core router tests — no live config I/O."""

    # ------------------------------------------------------------------
    # Non-slash pass-through
    # ------------------------------------------------------------------

    def test_01_non_slash_input_not_handled(self):
        """Plain text must NOT be handled by the router."""
        for text in ["hello", "Open Notepad", "what is the time?", "", "  "]:
            result = route(text)
            self.assertFalse(result.handled, f"Expected handled=False for {text!r}")

    # ------------------------------------------------------------------
    # Provider shortcuts
    # ------------------------------------------------------------------

    def test_02_gemini_shortcut_switches_provider_no_desktop_action(self):
        """/gemini must switch provider to gemini and launch nothing."""
        mock_cfg = _mock_config(provider="groq")
        dispatched = []

        with patch("core.commands.config", mock_cfg), \
             patch("core.tools.tool_dispatcher") as mock_disp:
            mock_disp.execute.side_effect = lambda *a, **k: dispatched.append(a)
            result = route("/gemini")

        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "gemini")
        self.assertIn("gemini", result.response.lower())
        self.assertEqual(mock_cfg._state["provider"], "gemini")
        self.assertEqual(dispatched, [], "tool_dispatcher.execute must NOT be called")

    def test_03_groq_shortcut_switches_provider_no_desktop_action(self):
        """/groq must switch provider to groq and launch nothing."""
        mock_cfg = _mock_config(provider="gemini")
        dispatched = []

        with patch("core.commands.config", mock_cfg), \
             patch("core.tools.tool_dispatcher") as mock_disp:
            mock_disp.execute.side_effect = lambda *a, **k: dispatched.append(a)
            result = route("/groq")

        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "groq")
        self.assertIn("groq", result.response.lower())
        self.assertEqual(mock_cfg._state["provider"], "groq")
        self.assertEqual(dispatched, [])

    def test_04_openai_shortcut(self):
        """/openai switches to openai provider."""
        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            result = route("/openai")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "openai")
        self.assertEqual(mock_cfg._state["provider"], "openai")

    def test_05_openrouter_shortcut(self):
        """/openrouter switches to openrouter provider."""
        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            result = route("/openrouter")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "openrouter")

    def test_06_ollama_shortcut(self):
        """/ollama switches to ollama provider."""
        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            result = route("/ollama")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "ollama")

    # ------------------------------------------------------------------
    # Provider + model selection in one command
    # ------------------------------------------------------------------

    def test_07_gemini_with_model_sets_both(self):
        """/gemini <model> must select the provider AND the requested model."""
        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            result = route("/gemini gemini-1.5-pro")

        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "gemini")
        self.assertEqual(result.model, "gemini-1.5-pro")
        self.assertEqual(mock_cfg._state["provider"], "gemini")
        self.assertEqual(mock_cfg._models.get("gemini"), "gemini-1.5-pro")

    def test_08_groq_with_model_sets_both(self):
        """/groq <model> selects provider and model."""
        mock_cfg = _mock_config()
        with patch("core.commands.config", mock_cfg):
            result = route("/groq llama-3.3-70b-versatile")
        self.assertEqual(result.provider, "groq")
        self.assertEqual(result.model, "llama-3.3-70b-versatile")
        self.assertEqual(mock_cfg._models.get("groq"), "llama-3.3-70b-versatile")

    def test_09_provider_command_with_name(self):
        """/provider gemini is equivalent to /gemini."""
        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            result = route("/provider gemini")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "gemini")

    def test_10_provider_command_without_arg_shows_current(self):
        """/provider alone reports the current provider without changing it."""
        mock_cfg = _mock_config(provider="groq", model="openai/gpt-oss-120b")
        with patch("core.commands.config", mock_cfg):
            result = route("/provider")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "groq")
        self.assertIn("groq", result.response.lower())
        # Provider must NOT have been changed
        self.assertEqual(mock_cfg._state["provider"], "groq")

    # ------------------------------------------------------------------
    # Unknown commands rejected — never reach LLM
    # ------------------------------------------------------------------

    def test_11_unknown_command_foobar_is_rejected(self):
        """/foobar must return handled=True with error=True and must NOT invoke LLM."""
        agent_calls = []
        disp_calls = []

        with patch("core.agent.agent") as mock_agent, \
             patch("core.tools.tool_dispatcher") as mock_disp:
            mock_agent.run_turn.side_effect = lambda *a, **k: agent_calls.append(a)
            mock_disp.execute.side_effect = lambda *a, **k: disp_calls.append(a)
            result = route("/foobar")

        self.assertTrue(result.handled)
        self.assertTrue(result.error)
        self.assertIn("foobar", result.response.lower())
        self.assertEqual(agent_calls, [], "agent.run_turn must NOT be called")
        self.assertEqual(disp_calls, [], "tool_dispatcher.execute must NOT be called")

    def test_12_unknown_command_launch_app_is_rejected(self):
        """/launch_app is not a registered command and must be rejected."""
        result = route("/launch_app chrome.exe")
        self.assertTrue(result.handled)
        self.assertTrue(result.error)

    def test_13_unknown_command_tzutil_is_rejected(self):
        """/tzutil (a system command masquerading as a slash-command) must be rejected."""
        result = route("/tzutil /s \"India Standard Time\"")
        self.assertTrue(result.handled)
        self.assertTrue(result.error)

    def test_14_bare_slash_is_rejected(self):
        """A bare '/' with nothing following must return an error."""
        result = route("/")
        self.assertTrue(result.handled)
        self.assertTrue(result.error)

    # ------------------------------------------------------------------
    # Existing commands preserved
    # ------------------------------------------------------------------

    def test_15_new_command_returns_sentinel(self):
        """/new returns handled=True with the __new_session__ sentinel."""
        result = route("/new")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.response, "__new_session__")

    def test_16_sessions_command_returns_sentinel(self):
        """/sessions returns the __list_sessions__ sentinel."""
        result = route("/sessions")
        self.assertTrue(result.handled)
        self.assertEqual(result.response, "__list_sessions__")

    def test_17_screen_command_returns_sentinel(self):
        """/screen returns the __show_screen__ sentinel."""
        result = route("/screen")
        self.assertTrue(result.handled)
        self.assertEqual(result.response, "__show_screen__")

    def test_18_clear_command_returns_sentinel(self):
        """/clear returns the __clear_screen__ sentinel."""
        result = route("/clear")
        self.assertTrue(result.handled)
        self.assertEqual(result.response, "__clear_screen__")

    def test_19_help_command_lists_all_commands(self):
        """/help lists at least the core commands."""
        result = route("/help")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        for expected in ("/new", "/provider", "/gemini", "/groq", "/model"):
            self.assertIn(expected, result.response)

    def test_20_model_command_set_model(self):
        """/model <id> sets the active model for the current provider."""
        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            result = route("/model my-custom-model")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.model, "my-custom-model")
        self.assertEqual(mock_cfg._models.get("groq"), "my-custom-model")

    def test_21_model_command_no_arg_shows_current(self):
        """/model alone shows the current model."""
        mock_cfg = _mock_config(provider="groq", model="openai/gpt-oss-120b")
        with patch("core.commands.config", mock_cfg):
            result = route("/model")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertIn("groq", result.response.lower())

    def test_22_free_models_command_returns_sentinel(self):
        """/free-models returns the __list_free_models__ sentinel."""
        result = route("/free-models")
        self.assertTrue(result.handled)
        self.assertEqual(result.response, "__list_free_models__")

    def test_23_gemini_models_command_returns_sentinel(self):
        """/gemini-models returns the __list_gemini_models__ sentinel."""
        result = route("/gemini-models")
        self.assertTrue(result.handled)
        self.assertEqual(result.response, "__list_gemini_models__")

    # ------------------------------------------------------------------
    # Case-insensitivity and whitespace robustness
    # ------------------------------------------------------------------

    def test_24_commands_are_case_insensitive(self):
        """/GEMINI and /Groq are handled the same as lowercase."""
        mock_cfg = _mock_config()
        with patch("core.commands.config", mock_cfg):
            r1 = route("/GEMINI")
            r2 = route("/Groq")
        self.assertEqual(r1.provider, "gemini")
        self.assertEqual(r2.provider, "groq")

    def test_25_leading_trailing_whitespace_stripped(self):
        """Leading/trailing whitespace around the input is ignored."""
        mock_cfg = _mock_config()
        with patch("core.commands.config", mock_cfg):
            result = route("  /gemini  ")
        self.assertTrue(result.handled)
        self.assertFalse(result.error)
        self.assertEqual(result.provider, "gemini")

    # ------------------------------------------------------------------
    # Provider validation
    # ------------------------------------------------------------------

    def test_26_provider_command_with_unknown_name_errors(self):
        """/provider unknownxyz returns an error without touching config."""
        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            result = route("/provider unknownxyz")
        self.assertTrue(result.handled)
        self.assertTrue(result.error)
        # Config must NOT have changed
        self.assertEqual(mock_cfg._state["provider"], "groq")

    # ------------------------------------------------------------------
    # GUI / CLI consistency invariant
    # ------------------------------------------------------------------

    def test_27_gui_and_cli_use_same_router(self):
        """
        Verify that both GUI on_send methods call route() before the agent,
        ensuring consistent command behaviour between GUI and CLI.

        This is verified structurally: we import both GUI modules and
        confirm they import route_command from core.commands.
        """
        import importlib
        import ast
        import pathlib

        project_root = pathlib.Path(__file__).parent.parent
        for rel_path in ("ui/screen_chat.py", "ui/screen_4_chat.py", "jerry.py"):
            full_path = project_root / rel_path
            source = full_path.read_text(encoding="utf-8")
            self.assertIn(
                "route_command",
                source,
                f"{rel_path} must import and call route_command",
            )
            self.assertIn(
                "from core.commands import route as route_command",
                source,
                f"{rel_path} must import route from core.commands",
            )

    def test_28_safety_no_tool_or_agent_call_on_any_slash_command(self):
        """
        Exhaustive check: for every registered slash-command, calling route()
        must never invoke tool_dispatcher.execute or agent.run_turn.
        """
        mock_cfg = _mock_config()
        agent_calls = []
        disp_calls = []

        commands_to_test = [
            "/new", "/sessions", "/screen", "/clear", "/help",
            "/model", "/model some-model", "/provider",
            "/provider groq", "/provider gemini",
            "/gemini", "/groq", "/openai", "/openrouter", "/ollama",
            "/gemini gemini-1.5-pro", "/groq llama-3-70b",
            "/free-models", "/openrouter-models", "/gemini-models",
        ]

        with patch("core.commands.config", mock_cfg), \
             patch("core.agent.agent") as mock_agent, \
             patch("core.tools.tool_dispatcher") as mock_disp:
            mock_agent.run_turn.side_effect = lambda *a, **k: agent_calls.append(a)
            mock_disp.execute.side_effect = lambda *a, **k: disp_calls.append(a)
            for cmd in commands_to_test:
                result = route(cmd)
                self.assertTrue(result.handled, f"route({cmd!r}) must be handled")

        self.assertEqual(agent_calls, [], "agent.run_turn must NEVER be called by route()")
        self.assertEqual(disp_calls, [], "tool_dispatcher.execute must NEVER be called by route()")

    def test_29_provider_switch_does_not_modify_env_or_api_keys(self):
        """
        Provider switching must only touch config, never .env or API keys.
        """
        import os as os_module
        env_before = dict(os_module.environ)

        mock_cfg = _mock_config(provider="groq")
        with patch("core.commands.config", mock_cfg):
            route("/gemini")
            route("/groq gemini-1.5-pro")
            route("/openai gpt-4o")

        env_after = dict(os_module.environ)
        # Check no new API key env vars were added
        for key in env_after:
            if key not in env_before:
                # Only fail if it looks like an API key
                self.assertFalse(
                    any(x in key.upper() for x in ("API_KEY", "SECRET", "TOKEN")),
                    f"route() unexpectedly set environment variable {key}",
                )
        # Confirm mock was not asked to set api keys
        mock_cfg.set_api_key.assert_not_called()

    def test_30_all_known_commands_are_handled(self):
        """
        Every command in KNOWN_COMMANDS must return handled=True when routed,
        with no exceptions raised.
        """
        mock_cfg = _mock_config()
        with patch("core.commands.config", mock_cfg):
            for cmd_name in KNOWN_COMMANDS:
                result = route(f"/{cmd_name}")
                self.assertTrue(
                    result.handled,
                    f"/{cmd_name} from KNOWN_COMMANDS must return handled=True",
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
