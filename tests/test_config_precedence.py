import os
import sys
import json
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import (
    config, ConfigManager, redact_secrets, mask_key_preview,
    DEFAULT_CONFIG, ENV_PATH
)

class TestConfigPrecedence(unittest.TestCase):
    """
    Regression test suite for Jerry 2.0 configuration loading and precedence.
    Ensures:
    1. Project-root .env is reliably loaded.
    2. Empty or whitespace environment variables do not silently override valid keys.
    3. Proper precedence between .env, environment, and jerry_config.json.
    4. Stale or dummy test keys in config are never used over real keys.
    5. Accidental whitespace is stripped from keys.
    6. Active model is consistent across DEFAULT_CONFIG and runtime.
    7. Secrets remain strictly redacted and masked in logs/previews.
    """

    def setUp(self):
        self._orig_config = json.loads(json.dumps(config.config))
        self._orig_env = dict(os.environ)

    def tearDown(self):
        config.config = self._orig_config
        config.save()
        os.environ.clear()
        os.environ.update(self._orig_env)

    def test_01_whitespace_stripping(self):
        """1. Ensure keys set or retrieved are cleanly stripped of whitespace."""
        config.set_api_key("openrouter", "   sk-or-v1-mytestkey   \n")
        key = config.get_api_key("openrouter")
        self.assertEqual(key, "sk-or-v1-mytestkey")

    def test_02_empty_env_var_does_not_shadow_env_file_or_config(self):
        """2. Empty string or whitespace in os.environ must NOT shadow valid configuration."""
        os.environ["OPENROUTER_API_KEY"] = "   "
        config.config["api_keys"]["openrouter"] = "sk-or-valid-from-config"
        
        # When .env has a real key, it should load or fall back to config
        key = config.get_api_key("openrouter")
        self.assertTrue(len(key) > 0)
        self.assertNotEqual(key, "   ")

    def test_03_dummy_test_keys_ignored(self):
        """3. Stale dummy mock keys saved in jerry_config.json are discarded."""
        # Save a dummy test key in config
        config.config["api_keys"]["openrouter"] = "sk-or-v1-abcdef0123456789dummy"
        
        # Clear env to see fallback
        if "OPENROUTER_API_KEY" in os.environ:
            del os.environ["OPENROUTER_API_KEY"]

        with patch.object(Path, "exists", return_value=False):
            key = config.get_api_key("openrouter")
            # Must discard dummy test key
            self.assertEqual(key, "")

    def test_04_model_consistency(self):
        """4. Active model matches configured provider default consistently."""
        config.set("provider", "openrouter")
        # Ensure default model is nvidia/nemotron-3.5-lightning:free
        self.assertEqual(DEFAULT_CONFIG["selected_models"]["openrouter"], "nvidia/nemotron-3.5-lightning:free")
        self.assertEqual(config.get_active_model(), "nvidia/nemotron-3.5-lightning:free")

        # Provider list also reports nvidia/nemotron-3.5-lightning:free
        provs = config.get_configured_providers()
        or_prov = next(p for p in provs if p["id"] == "openrouter")
        self.assertEqual(or_prov["model"], "nvidia/nemotron-3.5-lightning:free")

    def test_05_secret_masking_and_redaction(self):
        """5. Keys are strictly masked for UI and redacted in errors."""
        key = "sk-or-v1-1234567890abcdef1234567890abcdef81ed"
        preview = mask_key_preview(key)
        self.assertTrue(preview.startswith("sk-or-"))
        self.assertTrue(preview.endswith("81ed"))
        self.assertNotIn("abcdef", preview)

        error_log = f"Failed call: Authorization: Bearer {key}"
        redacted = redact_secrets(error_log)
        self.assertNotIn(key, redacted)
        self.assertIn("REDACTED", redacted)

    def test_06_api_key_source_reporting(self):
        """6. get_api_key_source accurately reports where the key originates."""
        if ENV_PATH.exists():
            source = config.get_api_key_source("openrouter")
            self.assertIn(source, [".env", "Environment"])

    def test_07_env_file_reliability(self):
        """7. Verify ENV_PATH points directly to project root .env."""
        expected = Path(__file__).parent.parent.resolve() / ".env"
        self.assertEqual(ENV_PATH, expected)

    def test_08_gemini_key_resolution_from_env(self):
        """8. Valid Gemini key in .env is resolved correctly."""
        # Clear process env to verify .env resolution
        for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            if var in os.environ:
                del os.environ[var]

        # Mock .env with valid Gemini key
        with patch("dotenv.dotenv_values", return_value={"GEMINI_API_KEY": "AIzaSyValidGeminiKeyFromEnv123456"}):
            with patch.object(Path, "exists", return_value=True):
                key = config.get_api_key("gemini")
                source = config.get_api_key_source("gemini")
                self.assertEqual(key, "AIzaSyValidGeminiKeyFromEnv123456")
                self.assertEqual(source, ".env")

    def test_09_empty_gemini_key_in_json_does_not_shadow_env(self):
        """9. An empty or whitespace Gemini key in jerry_config.json does NOT shadow valid .env key."""
        config.config["api_keys"]["gemini"] = "   "
        for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            if var in os.environ:
                del os.environ[var]

        with patch("dotenv.dotenv_values", return_value={"GEMINI_API_KEY": "AIzaSyKeyInDotEnvFile789"}):
            with patch.object(Path, "exists", return_value=True):
                key = config.get_api_key("gemini")
                source = config.get_api_key_source("gemini")
                self.assertEqual(key, "AIzaSyKeyInDotEnvFile789")
                self.assertEqual(source, ".env")

    def test_10_provider_switching_preserves_keys(self):
        """10. Switching between Gemini and OpenRouter does not overwrite either provider's key."""
        config.set_api_key("gemini", "AIzaSyGeminiKeyIsolationTest")
        config.set_api_key("openrouter", "sk-or-v1-OpenRouterKeyIsolationTest")

        config.set("provider", "gemini")
        self.assertEqual(config.get("provider"), "gemini")
        self.assertEqual(config.get_api_key("gemini"), "AIzaSyGeminiKeyIsolationTest")
        self.assertEqual(config.get_api_key("openrouter"), "sk-or-v1-OpenRouterKeyIsolationTest")

        config.set("provider", "openrouter")
        self.assertEqual(config.get("provider"), "openrouter")
        self.assertEqual(config.get_api_key("gemini"), "AIzaSyGeminiKeyIsolationTest")
        self.assertEqual(config.get_api_key("openrouter"), "sk-or-v1-OpenRouterKeyIsolationTest")

    def test_11_model_switching_preserves_keys_and_settings(self):
        """11. Switching models within Gemini does not clear the Gemini API key or settings."""
        config.set_api_key("gemini", "AIzaSyModelSwitchTestKey")
        config.set("provider", "gemini")

        # Switch to Gemma 4 31B
        config.set_active_model("gemini", "gemma-4-31b-it")
        self.assertEqual(config.get_active_model(), "gemma-4-31b-it")
        self.assertEqual(config.get_api_key("gemini"), "AIzaSyModelSwitchTestKey")

        # Switch to Gemini 2.5 Flash
        config.set_active_model("gemini", "gemini-2.5-flash")
        self.assertEqual(config.get_active_model(), "gemini-2.5-flash")
        self.assertEqual(config.get_api_key("gemini"), "AIzaSyModelSwitchTestKey")

        # Switch back to Gemma 4 31B
        config.set_active_model("gemini", "gemma-4-31b-it")
        self.assertEqual(config.get_active_model(), "gemma-4-31b-it")
        self.assertEqual(config.get_api_key("gemini"), "AIzaSyModelSwitchTestKey")

    def test_12_missing_key_handling(self):
        """12. Missing key returns empty string and source 'None' cleanly."""
        for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            if var in os.environ:
                del os.environ[var]
        config.config["api_keys"]["gemini"] = ""

        with patch("dotenv.dotenv_values", return_value={}):
            key = config.get_api_key("gemini")
            source = config.get_api_key_source("gemini")
            self.assertEqual(key, "")
            self.assertEqual(source, "None")

    def test_13_gemini_secret_redaction(self):
        """13. Gemini API keys are redacted from logs and errors."""
        secret_key = "AIzaSyB1234567890abcdef1234567890"
        err = f"API Error: Request to https://generativelanguage.googleapis.com failed with key {secret_key}"
        redacted = redact_secrets(err)
        self.assertNotIn(secret_key, redacted)
        self.assertIn("AIza***[REDACTED]***", redacted)

if __name__ == "__main__":
    unittest.main(verbosity=2)
