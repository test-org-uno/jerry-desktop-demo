import json
import os
import re
from pathlib import Path
from typing import Dict, Any

# Project root is strictly anchored to this file's directory (never cwd)
PROJECT_ROOT = Path(__file__).parent.resolve()
ENV_PATH = PROJECT_ROOT / ".env"

# Capture original process environment keys before load_dotenv potentially populates it
INITIAL_PROCESS_ENV = set(os.environ.keys())

try:
    from dotenv import load_dotenv
    if ENV_PATH.exists():
        # Do not override existing process environment variables so Priority 1 is preserved
        load_dotenv(dotenv_path=ENV_PATH, override=False)
except ImportError:
    pass

CONFIG_FILE = PROJECT_ROOT / "jerry_config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "provider": "groq",  # "groq", "gemini", "openai", "ollama", "anthropic", "openrouter"
    "api_keys": {
        "openai": "",
        "gemini": "",
        "groq": "",
        "anthropic": "",
        "openrouter": ""
    },
    "ollama_base_url": "http://localhost:11434",
    "selected_models": {
        "ollama": "llama3.2",
        "openai": "gpt-4o-mini",
        "gemini": "gemini-2.5-flash",
        "groq": "openai/gpt-oss-120b",
        "anthropic": "claude-3-5-sonnet-20241022",
        "openrouter": "nvidia/nemotron-3.5-lightning:free"
    },
    "corner": "bottom-right",  # "bottom-right", "bottom-left", "top-right", "top-left"
    "hotkey": "ctrl+space",
    "always_on_top": True,
    "width": 400,
    "height": 620,
    "opacity": 0.96,
    "current_session_id": "default"
}

def redact_secrets(text: str) -> str:
    """Masks API keys and secrets so they never appear in logs or errors."""
    if not isinstance(text, str):
        return text
    # Mask OpenRouter keys (sk-or-v1-... or sk-or-...)
    text = re.sub(r'sk-or-[A-Za-z0-9_-]{10,}', 'sk-or-***[REDACTED]***', text)
    # Mask Groq keys (gsk_...)
    text = re.sub(r'gsk_[A-Za-z0-9_-]{15,}', 'gsk_***[REDACTED]***', text)
    # Mask Gemini keys (AIza...)
    text = re.sub(r'AIza[A-Za-z0-9_-]{25,}', 'AIza***[REDACTED]***', text)
    # Mask OpenAI / Anthropic keys (sk-...)
    text = re.sub(r'sk-[A-Za-z0-9_-]{15,}', 'sk-***[REDACTED]***', text)
    # Mask Bearer token headers in error messages
    text = re.sub(r'Bearer\s+[A-Za-z0-9._-]{15,}', 'Bearer ***[REDACTED]***', text, flags=re.IGNORECASE)
    return text

def mask_key_preview(key: str) -> str:
    """Returns a safe masked representation of an API key for UI displays."""
    if not key or not isinstance(key, str):
        return ""
    if len(key) <= 8:
        return "••••••••"
    return f"{key[:6]}••••••••{key[-4:]}"

class ConfigManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(ConfigManager, cls).__new__(cls)
            cls._instance.config = cls._instance._load()
        return cls._instance

    def _load(self) -> Dict[str, Any]:
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    # Merge with defaults
                    merged = DEFAULT_CONFIG.copy()
                    merged.update(data)
                    return merged
            except Exception as e:
                print(f"[Jerry Config] Error loading config: {e}. Falling back to defaults.")
        return DEFAULT_CONFIG.copy()

    def save(self):
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2)
        except Exception as e:
            print(f"[Jerry Config] Error saving config: {e}")

    def get(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def set(self, key: str, value: Any):
        self.config[key] = value
        self.save()

    def get_api_key(self, provider: str) -> str:
        """
        Resolves API key with strict precedence:
        1. Process environment (os.environ)
        2. Project-root .env (PROJECT_ROOT / .env)
        3. jerry_config.json
        Empty or whitespace values at any level never overwrite or shadow valid keys.
        """
        provider_lower = (provider or "").strip().lower()
        env_var = f"{provider_lower.upper()}_API_KEY"
        
        # 1. Process environment
        env_val = os.environ.get(env_var, "").strip()
        if not env_val and provider_lower == "gemini":
            env_val = os.environ.get("GOOGLE_API_KEY", "").strip()
        if env_val:
            return env_val

        # 2. Project-root .env file directly (handles cases where an empty env var masked .env)
        if ENV_PATH.exists():
            try:
                from dotenv import dotenv_values
                env_vals = dotenv_values(ENV_PATH)
                dot_val = (env_vals.get(env_var) or "").strip()
                if not dot_val and provider_lower == "gemini":
                    dot_val = (env_vals.get("GOOGLE_API_KEY") or "").strip()
                if dot_val:
                    return dot_val
            except Exception:
                pass

        # Check sibling fallback if running in a cloned subfolder
        sibling_env = PROJECT_ROOT.parent / "Jerry" / ".env"
        if sibling_env.exists():
            try:
                from dotenv import dotenv_values
                s_vals = dotenv_values(sibling_env)
                s_val = (s_vals.get(env_var) or "").strip()
                if not s_val and provider_lower == "gemini":
                    s_val = (s_vals.get("GOOGLE_API_KEY") or "").strip()
                if s_val:
                    return s_val
            except Exception:
                pass

        # 3. jerry_config.json
        keys = self.config.get("api_keys", {})
        cfg_val = (keys.get(provider_lower) or "").strip()
        # Discard dummy mock keys that might have been accidentally saved by older tests
        if cfg_val and "abcdef0123456789" in cfg_val:
            cfg_val = ""

        return cfg_val

    def get_api_key_source(self, provider: str) -> str:
        """
        Returns the source of the API key matching the resolution precedence:
        1. Environment
        2. .env
        3. jerry_config.json
        4. None
        """
        provider_lower = (provider or "").strip().lower()
        env_var = f"{provider_lower.upper()}_API_KEY"

        # 1. Process environment (explicitly set before .env was loaded)
        is_in_proc_env = (env_var in INITIAL_PROCESS_ENV and os.environ.get(env_var, "").strip()) or \
                         (provider_lower == "gemini" and "GOOGLE_API_KEY" in INITIAL_PROCESS_ENV and os.environ.get("GOOGLE_API_KEY", "").strip())
        if is_in_proc_env:
            return "Environment"

        # 2. Project-root .env
        if ENV_PATH.exists():
            try:
                from dotenv import dotenv_values
                env_vals = dotenv_values(ENV_PATH)
                dot_val = (env_vals.get(env_var) or "").strip()
                if not dot_val and provider_lower == "gemini":
                    dot_val = (env_vals.get("GOOGLE_API_KEY") or "").strip()
                if dot_val:
                    return ".env"
            except Exception:
                pass

        # Check sibling fallback
        sibling_env = PROJECT_ROOT.parent / "Jerry" / ".env"
        if sibling_env.exists():
            try:
                from dotenv import dotenv_values
                s_vals = dotenv_values(sibling_env)
                s_val = (s_vals.get(env_var) or "").strip()
                if not s_val and provider_lower == "gemini":
                    s_val = (s_vals.get("GOOGLE_API_KEY") or "").strip()
                if s_val:
                    return ".env"
            except Exception:
                pass

        # Fallback to os.environ if dynamically populated (e.g. in test fixtures)
        env_val = os.environ.get(env_var, "").strip()
        if not env_val and provider_lower == "gemini":
            env_val = os.environ.get("GOOGLE_API_KEY", "").strip()
        if env_val:
            return "Environment"

        # 3. jerry_config.json
        keys = self.config.get("api_keys", {})
        cfg_val = (keys.get(provider_lower) or "").strip()
        if cfg_val and "abcdef0123456789" not in cfg_val:
            return "jerry_config.json"

        return "None"

    def set_api_key(self, provider: str, key: str):
        provider_lower = (provider or "").strip().lower()
        clean_key = (key or "").strip()
        if "api_keys" not in self.config:
            self.config["api_keys"] = {}
        self.config["api_keys"][provider_lower] = clean_key
        self.save()
        if clean_key:
            os.environ[f"{provider_lower.upper()}_API_KEY"] = clean_key

    def get_active_model(self) -> str:
        provider = self.config.get("provider", "groq")
        models = self.config.get("selected_models", {})
        default_model = DEFAULT_CONFIG.get("selected_models", {}).get(provider, "openai/gpt-oss-120b")
        return models.get(provider, default_model)

    def set_active_model(self, provider: str, model_name: str):
        if "selected_models" not in self.config:
            self.config["selected_models"] = {}
        self.config["selected_models"][provider] = (model_name or "").strip()
        self.save()

    def get_configured_providers(self) -> list[dict]:
        """Returns list of providers and their status."""
        provs = []
        
        # Groq (Default)
        groq_key = self.get_api_key("groq")
        provs.append({
            "id": "groq",
            "name": "Groq (Ultra-Fast)",
            "configured": bool(groq_key),
            "model": self.config.get("selected_models", {}).get("groq", "openai/gpt-oss-120b")
        })

        # Gemini
        gem_key = self.get_api_key("gemini")
        provs.append({
            "id": "gemini",
            "name": "Google Gemini",
            "configured": bool(gem_key),
            "model": self.config.get("selected_models", {}).get("gemini", "gemini-2.5-flash")
        })

        # OpenAI
        oai_key = self.get_api_key("openai")
        provs.append({
            "id": "openai",
            "name": "OpenAI",
            "configured": bool(oai_key),
            "model": self.config.get("selected_models", {}).get("openai", "gpt-4o-mini")
        })

        # Ollama
        provs.append({
            "id": "ollama",
            "name": "Ollama (Local)",
            "configured": True,
            "model": self.config.get("selected_models", {}).get("ollama", "llama3.2")
        })

        # OpenRouter
        or_key = self.get_api_key("openrouter")
        provs.append({
            "id": "openrouter",
            "name": "OpenRouter (400+ Models, Free Tier)",
            "configured": bool(or_key),
            "model": self.config.get("selected_models", {}).get(
                "openrouter",
                DEFAULT_CONFIG["selected_models"]["openrouter"]
            )
        })

        # Anthropic
        ant_key = self.get_api_key("anthropic")
        provs.append({
            "id": "anthropic",
            "name": "Anthropic Claude",
            "configured": bool(ant_key),
            "model": self.config.get("selected_models", {}).get("anthropic", "claude-3-5-sonnet-20241022")
        })

        return provs

    def is_model_connected(self) -> bool:
        """Accurately checks whether the active provider is configured with an API key."""
        provider = self.config.get("provider", "groq")
        if provider != "ollama":
            key = self.get_api_key(provider)
            return bool(key and key.strip())
        
        # For Ollama, check if base_url is set or if any cloud provider has a key
        # If user explicitly selected Ollama and configured it, check if server responds
        try:
            import httpx
            base_url = self.config.get("ollama_base_url", "http://localhost:11434").rstrip("/")
            r = httpx.get(f"{base_url}/api/version", timeout=0.8)
            return r.status_code == 200
        except Exception:
            # If Ollama is offline and no other key is configured, not connected
            return False

def discover_openrouter_free_models(support_tools_only: bool = True) -> list[dict]:
    """
    Discovers free models from OpenRouter API catalogue.
    Prioritizes models supporting tool calling for Jerry's autonomous execution.
    Falls back to curated verified list if offline or rate-limited.
    """
    curated = [
        {"id": "google/gemma-4-31b-it:free", "name": "Google: Gemma 4 31B (Free)", "context_length": 131072, "supports_tools": True},
        {"id": "google/gemma-4-26b-a4b-it:free", "name": "Google: Gemma 4 26B (Free)", "context_length": 131072, "supports_tools": True},
        {"id": "nvidia/nemotron-3.5-lightning:free", "name": "NVIDIA: Nemotron 3.5 Lightning (Free)", "context_length": 131072, "supports_tools": True},
        {"id": "meta-llama/llama-3.3-70b-instruct:free", "name": "Meta: Llama 3.3 70B Instruct (Free)", "context_length": 131072, "supports_tools": True},
        {"id": "openrouter/free", "name": "OpenRouter Free Router (Auto-selects best free tool model)", "context_length": 32768, "supports_tools": True},
    ]
    try:
        import httpx
        r = httpx.get("https://openrouter.ai/api/v1/models", timeout=4.0)
        if r.status_code == 200:
            data = r.json().get("data", [])
            discovered = []
            for m in data:
                mid = m.get("id", "")
                pricing = m.get("pricing", {})
                is_free = mid.endswith(":free") or (pricing.get("prompt") == "0" and pricing.get("completion") == "0")
                if not is_free:
                    continue
                params = m.get("supported_parameters", []) or []
                has_tools = ("tools" in params or "function_calling" in params)
                if support_tools_only and not has_tools:
                    continue
                discovered.append({
                    "id": mid,
                    "name": m.get("name", mid),
                    "context_length": m.get("context_length", 0),
                    "supports_tools": has_tools,
                    "description": m.get("description", "")
                })
            if discovered:
                return discovered
    except Exception:
        pass
    return curated

def test_openrouter_connection(api_key: str = "") -> dict:
    """
    Tests connection to OpenRouter API with provided or configured key.
    Returns structured result without logging secrets.
    """
    key = api_key or config.get_api_key("openrouter")
    if not key:
        return {"success": False, "status_code": 0, "message": "No OpenRouter API key provided or configured in .env"}
    try:
        import httpx
        headers = {
            "Authorization": f"Bearer {key}",
            "HTTP-Referer": "https://github.com/jerry-ai",
            "X-Title": "Jerry 2.0 Desktop Agent"
        }
        r = httpx.get("https://openrouter.ai/api/v1/auth/key", headers=headers, timeout=5.0)
        if r.status_code == 200:
            data = r.json().get("data", {})
            limit = data.get("limit")
            usage = data.get("usage", 0)
            label = data.get("label", "Key active")
            return {
                "success": True,
                "status_code": 200,
                "message": f"Connected! {label} (Usage: ${usage:.3f} / Limit: {limit if limit is not None else 'Unlimited'})"
            }
        elif r.status_code == 401:
            return {"success": False, "status_code": 401, "message": "Authentication failed: Invalid OpenRouter API key."}
        elif r.status_code == 402:
            return {"success": False, "status_code": 402, "message": "Payment / Credit issue: Insufficient credits on OpenRouter."}
        elif r.status_code == 403:
            return {"success": False, "status_code": 403, "message": "Access restricted / forbidden on OpenRouter."}
        else:
            return {"success": False, "status_code": r.status_code, "message": f"OpenRouter returned HTTP {r.status_code}: {redact_secrets(r.text)}"}
    except Exception as e:
        return {"success": False, "status_code": 0, "message": f"Connection error: {redact_secrets(str(e))}"}

SUPPORTED_GEMINI_MODELS = [
    {"id": "gemini-2.5-flash", "name": "Gemini 2.5 Flash (Fast, Multimodal)", "supports_tools": True},
    {"id": "gemma-4-31b-it", "name": "Gemma 4 31B (Open-Weight Dense Multimodal, Tool-Calling)", "supports_tools": True},
    {"id": "gemma-4-26b-a4b-it", "name": "Gemma 4 26B (Open-Weight MoE, Tool-Calling)", "supports_tools": True},
    {"id": "gemini-1.5-pro", "name": "Gemini 1.5 Pro (Deep Reasoning)", "supports_tools": True},
    {"id": "gemini-1.5-flash", "name": "Gemini 1.5 Flash (Lightweight)", "supports_tools": True},
]

def get_supported_gemini_models() -> list[dict]:
    """Returns curated list of Google Gemini models with native tool calling."""
    return list(SUPPORTED_GEMINI_MODELS)

def test_gemini_connection(api_key: str = "", model: str = "") -> dict:
    """
    Tests connection to Google Gemini API with provided or configured key and model.
    Returns structured result without logging secrets.
    """
    key = api_key or config.get_api_key("gemini")
    if not key:
        return {"success": False, "status_code": 0, "message": "No Gemini API key provided or configured in .env"}
    try:
        import httpx
        target_model = model or config.get("selected_models", {}).get("gemini", "gemini-2.5-flash")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent?key={key}"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": "ping"}]}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 5}
        }
        r = httpx.post(url, json=payload, timeout=8.0)
        if r.status_code == 200:
            return {"success": True, "status_code": 200, "message": f"Connected to Gemini API ({target_model})!"}
        elif r.status_code in (401, 403):
            return {"success": False, "status_code": r.status_code, "message": f"Authentication failed: Invalid Gemini API key (HTTP {r.status_code})."}
        elif r.status_code == 429:
            return {"success": False, "status_code": 429, "message": "Gemini rate limit or quota exceeded (HTTP 429)."}
        else:
            return {"success": False, "status_code": r.status_code, "message": f"Gemini API returned HTTP {r.status_code}: {redact_secrets(r.text)}"}
    except Exception as e:
        return {"success": False, "status_code": 0, "message": f"Connection error: {redact_secrets(str(e))}"}

config = ConfigManager()
