"""
Configuration for the coding agent
"""

import os
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

SUPPORTED_PROVIDERS = ("deepseek", "openai", "openrouter")


class Config:
    """Configuration class for the coding agent"""
    
    # API Configuration
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
    
    # DeepSeek configuration (OpenAI-compatible API)
    DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    # Thinking mode: "enabled" (DeepSeek default) or "disabled"
    DEEPSEEK_THINKING = os.getenv("DEEPSEEK_THINKING", "enabled").lower()
    
    # Provider selection (deepseek, openai, or openrouter)
    PROVIDER = os.getenv("PROVIDER", "deepseek").lower()
    
    # Default model
    DEFAULT_MODEL = os.getenv("DEFAULT_MODEL", "deepseek-flash")
    
    # OpenRouter configuration
    OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
    
    # Agent configuration
    MAX_ITERATIONS = int(os.getenv("MAX_ITERATIONS", "50"))
    MAX_TOKENS = int(os.getenv("MAX_TOKENS", "8192"))
    
    # System configuration
    WORKING_DIRECTORY = os.getenv("WORKING_DIRECTORY", os.getcwd())
    
    @classmethod
    def get_provider(cls) -> str:
        """Get the configured provider"""
        return cls.PROVIDER
    
    @classmethod
    def get_api_key(cls, provider: str = None) -> str:
        """Get API key for specified provider (or configured provider if not specified)"""
        if provider is None:
            provider = cls.PROVIDER
        
        if provider == "deepseek":
            if not cls.DEEPSEEK_API_KEY:
                raise ValueError("DEEPSEEK_API_KEY not set in .env file")
            return cls.DEEPSEEK_API_KEY
        elif provider == "openai":
            if not cls.OPENAI_API_KEY:
                raise ValueError("OPENAI_API_KEY not set in .env file")
            return cls.OPENAI_API_KEY
        elif provider == "openrouter":
            if not cls.OPENROUTER_API_KEY:
                raise ValueError("OPENROUTER_API_KEY not set in .env file")
            return cls.OPENROUTER_API_KEY
        else:
            raise ValueError(f"Unknown provider: {provider}. Must be one of: {', '.join(SUPPORTED_PROVIDERS)}")
    
    @classmethod
    def get_base_url(cls) -> str:
        """Get base URL for the configured provider"""
        if cls.PROVIDER == "openrouter":
            return cls.OPENROUTER_BASE_URL
        if cls.PROVIDER == "deepseek":
            return cls.DEEPSEEK_BASE_URL
        return None  # Use the SDK default for openai

    @staticmethod
    def map_model_to_openrouter(model: str) -> str:
        """Map a native OpenAI model id to an OpenRouter model id.

        Used by the OpenRouter fallback so a user with ONLY an OPENROUTER_API_KEY
        can still run a task written for OpenAI.

          - already-prefixed ids (contain "/") are passed through unchanged
          - gpt-* / o1-*    -> openai/<model>
          - anything else   -> returned unchanged (best effort)
        """
        if "/" in model:
            return model  # already an OpenRouter id
        m = model.lower()
        if m.startswith("gpt-") or m.startswith("o1"):
            return f"openai/{model}"
        return model

    @classmethod
    def resolve(cls) -> dict:
        """Resolve the effective (provider, api_key, base_url, model).

        If PROVIDER=openai but no OPENAI_API_KEY is configured while an
        OPENROUTER_API_KEY is available, transparently route through OpenRouter
        (prefixed model id).

        Returns a dict: {provider, api_key, base_url, model,
                         requested_provider, fell_back}.
        """
        requested = cls.PROVIDER
        model = cls.DEFAULT_MODEL

        if requested in ("deepseek", "openrouter"):
            return {
                "provider": requested,
                "api_key": cls.get_api_key(requested),
                "base_url": cls.get_base_url(),
                "model": model,
                "requested_provider": requested,
                "fell_back": False,
            }

        if requested == "openai":
            if cls.OPENAI_API_KEY:
                return {
                    "provider": "openai",
                    "api_key": cls.OPENAI_API_KEY,
                    "base_url": None,
                    "model": model,
                    "requested_provider": requested,
                    "fell_back": False,
                }
            # No direct key -> fall back to OpenRouter if we have that key.
            if cls.OPENROUTER_API_KEY:
                return {
                    "provider": "openrouter",
                    "api_key": cls.OPENROUTER_API_KEY,
                    "base_url": cls.OPENROUTER_BASE_URL,
                    "model": cls.map_model_to_openrouter(model),
                    "requested_provider": requested,
                    "fell_back": True,
                }
            raise ValueError(
                "No OPENAI_API_KEY set and no OPENROUTER_API_KEY available for fallback."
            )

        raise ValueError(f"Unknown provider: {requested}. Must be one of: {', '.join(SUPPORTED_PROVIDERS)}")

    @classmethod
    def validate(cls):
        """Validate configuration (fallback-aware)."""
        # resolve() raises a clear error if the required API key is missing.
        resolved = cls.resolve()
        provider = cls.get_provider()

        # Validate model name only on the direct provider path; OpenRouter
        # accepts any model id.
        if not resolved["fell_back"]:
            if provider == "openai" and not any(cls.DEFAULT_MODEL.startswith(p) for p in ["gpt-", "o1-"]):
                raise ValueError(f"Model '{cls.DEFAULT_MODEL}' is not valid for OpenAI. Use a model starting with 'gpt-' or 'o1-'")
            elif provider == "deepseek" and not cls.DEFAULT_MODEL.startswith("deepseek"):
                raise ValueError(f"Model '{cls.DEFAULT_MODEL}' is not valid for DeepSeek. Use e.g. 'deepseek-flash' or 'deepseek-v4-pro'")
