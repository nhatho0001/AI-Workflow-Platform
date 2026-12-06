from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Application settings
    APP_NAME: str =  "AI-Workflow-Platform"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False 

    # Database settings
    DB_HOST: str
    DB_PORT: int
    DB_USER: str
    DB_PASSWORD: str
    DB_NAME: str

    # JWT settings
    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int
    JWT_REFRESH_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 ngày
    SECRET_KEY: str

    # AI providers — key để trống = provider chưa bật (chỉ lỗi khi có model dùng provider đó được gọi)
    OPENAI_API_KEY: str | None = None
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    ANTHROPIC_API_KEY: str | None = None
    OPENROUTER_API_KEY: str | None = None
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OLLAMA_API_KEY: str | None = None  # chỉ cần với Ollama Cloud
    OLLAMA_BASE_URL: str = "http://localhost:11434/v1"  # endpoint tương thích OpenAI của Ollama
    GEMINI_API_KEY: str | None = None
    GEMINI_BASE_URL: str = "https://gemini.api.cloud.yandex.net/v1"  # endpoint tương thích OpenAI của Gemini
    AI_REQUEST_TIMEOUT: float = 120.0  # giây
    # Thử lại khi lỗi tạm thời (429/5xx). Lưu ý: Gemini hiểu đây là TỔNG số lần gọi (HttpRetryOptions.attempts),
    # OpenAI/Anthropic hiểu là số lần THỬ LẠI. Free tier Gemini hay bị 503 "high demand" nên để >= 4.
    AI_MAX_RETRIES: int = 4

    KNOWLEDGE_STORAGE_DIR: str = "/data/knowledge"
    KNOWLEDGE_MAX_FILE_SIZE: int = 20 * 1024 * 1024      # 20 MB mỗi file
    KNOWLEDGE_MAX_FILES_PER_UPLOAD: int = 10

    # CORS settings
    CORS_ORIGINS: List[str] = ["*"]  # Allow all origins by default
    @property
    def DATABASE_URL(self) -> str:
        return f"postgresql+asyncpg://{self.DB_USER}:{self.DB_PASSWORD}@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"

settings = Settings()