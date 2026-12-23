from typing import List, Union
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import AnyHttpUrl, field_validator


class Settings(BaseSettings):
    PROJECT_NAME: str = "AI Content Factory"
    API_V1_STR: str = "/api/v1"
    BACKEND_CORS_ORIGINS: List[AnyHttpUrl] = []

    ENV: str = "development"
    PROFILE: str = "5090"

    # Native local Ollama API configuration.
    OLLAMA_HOST: str = "http://localhost:11434"
    DEFAULT_MODEL: str = "qwen3.8:27b"
    LLM_DEFAULT_MODEL: str = "qwen3.8:27b"

    # Admin key protects destructive/admin-only operations and diagnostics.
    # Leave empty for local development; production must configure it.
    ADMIN_API_KEY: str = ""

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> Union[List[str], str]:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        if isinstance(v, (list, str)):
            return v
        raise ValueError(v)

    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_HOST: str = "127.0.0.1"
    POSTGRES_PORT: str = "5432"
    POSTGRES_DB: str = "congen"

    REDIS_HOST: str = "127.0.0.1"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0

    # Local-only semantic video inspection; opt in with a vision-capable Ollama model.
    ENABLE_VISUAL_QA: bool = False
    # Inspect every Wan scene locally after rendering; failed clips get one targeted retry.
    ENABLE_RENDERED_SCENE_REVIEW: bool = True
    # Run a local Ollama story director before media generation; fail closed on incoherent plans.
    ENABLE_STORY_DIRECTOR: bool = True
    # Use the unified short-form ReelDirectorAgent for 15-50s Reels/Shorts/TikTok.
    ENABLE_REEL_DIRECTOR: bool = True
    VISION_QA_MODEL: str = "qwen3.8:27b"
    VISION_QA_TIMEOUT_SECONDS: int = 180

    ALLOW_QA_FALLBACK: bool = False
    ALLOW_EXTERNAL_GENERATION: bool = False
    ALLOW_EXTERNAL_RESEARCH: bool = False
    ALLOW_EXTERNAL_QUOTES: bool = False
    ALLOW_EXTERNAL_TTS: bool = False
    PIPER_BINARY_PATH: str = ""
    PIPER_MODEL_PATH: str = ""
    KOKORO_ONNX_PROVIDER: str = "CPUExecutionProvider"

    HIGGSFIELD_API_KEY_ID: str = ""
    HIGGSFIELD_API_KEY_SECRET: str = ""
    HIGGSFIELD_VIDEO_MODEL: str = "minimax/h3/text-to-video"
    COMFYUI_HOST: str = "http://127.0.0.1:8188"
    COMFYUI_PATH: str = ""
    APPROVED_COMFYUI_ROOTS: str = ""
    ALLOW_COMFYUI_AUTO_LAUNCH: bool = False
    ALLOW_DRAMA_AUTO_E2E: bool = False
    ENABLE_WAN_INFINITETALK: bool = False

    @property
    def REDIS_URL(self) -> str:
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"

    @property
    def ASSETS_DIR(self) -> str:
        import os
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base_dir, "data", "assets")

    @property
    def SQLALCHEMY_DATABASE_URI(self) -> str:
        return f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    @property
    def SYNC_SQLALCHEMY_DATABASE_URI(self) -> str:
        return f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    model_config = SettingsConfigDict(
        case_sensitive=True,
        env_file=(
            ".env",
            __file__.replace("\\", "/").rsplit("/apps/api/app/core/config.py", 1)[0] + "/.env",
        ),
        extra="ignore",
    )


settings = Settings()
