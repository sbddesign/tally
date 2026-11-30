"""Model, server and runtime configuration.

Everything model-specific goes through `make_lm()` so other providers can be
plugged in (any LiteLLM-style provider string DSPy understands works:
"openai/...", "anthropic/...", ...). The tally server the agent talks to is
described by `ServerConfig`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import dspy

PACKAGE_DIR = Path(__file__).resolve().parent
PROMPTS_DIR = PACKAGE_DIR / "prompts"

DEFAULT_MODEL = "gemma4:e4b-it-qat"
DEFAULT_PROVIDER = "ollama"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_TALLY_URL = "http://127.0.0.1:8420"


def config_file() -> Path:
    """~/.config/tally/env (or $XDG_CONFIG_HOME/tally/env): KEY=VALUE lines written by the installer."""
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "tally" / "env"


def load_config_file(path: Path | None = None) -> dict[str, str]:
    """Read the config file into os.environ for keys that are not already set. Returns what was loaded."""
    path = path or config_file()
    loaded: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return loaded
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if key.startswith("TALLY_") and key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


_FILE_VALUES = load_config_file()


def token_from_config_file(token: str) -> bool:
    """Whether this process loaded the current token from its private config file."""
    return bool(token) and token == _FILE_VALUES.get("TALLY_API_TOKEN")


def _env_bool(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class ModelConfig:
    provider: str = field(default_factory=lambda: os.environ.get("TALLY_AGENT_PROVIDER", DEFAULT_PROVIDER))
    model: str = field(default_factory=lambda: os.environ.get("TALLY_AGENT_MODEL", DEFAULT_MODEL))
    api_base: str | None = field(default_factory=lambda: os.environ.get("TALLY_AGENT_API_BASE"))
    api_key: str | None = field(default_factory=lambda: os.environ.get("TALLY_AGENT_API_KEY"))
    temperature: float = field(default_factory=lambda: float(os.environ.get("TALLY_AGENT_TEMPERATURE", "0.0")))
    max_tokens: int = field(default_factory=lambda: int(os.environ.get("TALLY_AGENT_MAX_TOKENS", "4000")))
    num_ctx: int = field(default_factory=lambda: int(os.environ.get("TALLY_AGENT_NUM_CTX", "16384")))
    # Ollama "thinking" models (Gemma 4, Qwen 3, ...) emit hidden reasoning tokens on every
    # call by default — ~10x more generated tokens for a tool call. The ReAct loop already
    # has an explicit thought field, so thinking is off unless TALLY_AGENT_THINK=1.
    think: bool = field(default_factory=lambda: _env_bool("TALLY_AGENT_THINK"))

    @property
    def lm_name(self) -> str:
        if self.provider == "ollama":
            return f"ollama_chat/{self.model}"
        return f"{self.provider}/{self.model}"

    @property
    def slug(self) -> str:
        """Filesystem-safe name used to store optimized prompts per model."""
        return f"{self.provider}__{self.model}".replace("/", "_").replace(":", "-")

    def optimized_prompt_path(self) -> Path:
        return PROMPTS_DIR / f"{self.slug}.json"


@dataclass
class ServerConfig:
    """Where the tally server is and how to authenticate to it."""

    book: str | None = field(default_factory=lambda: os.environ.get("TALLY_BOOK") or None)
    url: str = field(default_factory=lambda: os.environ.get("TALLY_URL", DEFAULT_TALLY_URL))
    token: str = field(default_factory=lambda: os.environ.get("TALLY_API_TOKEN", ""))


def make_lm(cfg: ModelConfig | None = None) -> dspy.LM:
    import dspy
    import litellm

    # Configuration and MCP startup must not initialize a model provider or fetch its cost map.
    litellm.telemetry = False
    cfg = cfg or ModelConfig()
    kwargs: dict = dict(temperature=cfg.temperature, max_tokens=cfg.max_tokens)
    if cfg.provider == "ollama":
        from .model_guard import GuardedOllamaLM

        kwargs["api_base"] = cfg.api_base or DEFAULT_OLLAMA_URL
        kwargs["api_key"] = cfg.api_key or ""
        kwargs["num_ctx"] = cfg.num_ctx
        kwargs["think"] = cfg.think
        return GuardedOllamaLM(cfg.lm_name, **kwargs)
    else:
        if cfg.api_base:
            kwargs["api_base"] = cfg.api_base
        if cfg.api_key:
            kwargs["api_key"] = cfg.api_key
    return dspy.LM(cfg.lm_name, **kwargs)
