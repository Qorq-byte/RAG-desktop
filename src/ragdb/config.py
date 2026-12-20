"""Application configuration loading and validation."""

from pathlib import Path, PureWindowsPath
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class ConfigSection(BaseModel):
    """Base model for strict configuration sections."""

    model_config = ConfigDict(extra="forbid")


class StorageSettings(ConfigSection):
    data_dir: Path = Path(".data")
    sqlite_filename: str = "ragdb.sqlite3"
    chroma_directory: str = "chroma"

    @field_validator("sqlite_filename", "chroma_directory")
    @classmethod
    def validate_relative_path(cls, value: str) -> str:
        # Check Windows syntax on every host, including archives verified elsewhere.
        path = PureWindowsPath(value)
        if (not path.parts or path.anchor or any(ord(c) < 32 or c in '<>:"|?*' for c in value)
                or any(part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                       for part in path.parts)):
            raise ValueError("存储子路径必须是数据目录内的有效相对路径，不能包含盘符或上级目录。")
        return value

    @property
    def account_files(self) -> tuple[str, ...]:
        """Known files that must stay separate and below the account root."""
        return (
            self.sqlite_filename, f"{self.chroma_directory}/chroma.sqlite3", "logs/ragdb.log",
            "profile.json", "profile.tmp", "profile-avatar.png", "profile-avatar.tmp.png",
            ".embedding-config.pending",
        )

    @model_validator(mode="after")
    def validate_distinct_paths(self) -> Self:
        files = {PureWindowsPath(path) for path in self.account_files}
        directories = {parent for file in files for parent in file.parents}
        directories.update((PureWindowsPath("cache"), PureWindowsPath("cache/repos")))
        if len(files) != len(self.account_files) or files & directories:
            raise ValueError("SQLite 文件、向量目录和账号文件不能占用同一路径。")
        return self


class AuthSettings(ConfigSection):
    """Public Supabase Auth client configuration (never a service-role key)."""

    url: str = ""
    publishable_key: str = ""


class EmbeddingSettings(ConfigSection):
    provider: Literal["local", "ollama", "cloud"] = "local"
    local_model: str = "BAAI/bge-small-zh-v1.5"
    ollama_model: str = "embeddinggemma:latest"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_timeout_seconds: float = Field(default=120.0, gt=0)
    cloud_model: str = "text-embedding-3-small"
    cloud_base_url: str = "https://api.openai.com/v1"
    cloud_api_key: SecretStr | None = None
    cloud_timeout_seconds: float = Field(default=30.0, gt=0)
    batch_size: int = Field(default=16, ge=1)


class ChunkingSettings(ConfigSection):
    max_characters: int = Field(default=1200, ge=200)
    overlap_characters: int = Field(default=200, ge=0)

    @model_validator(mode="after")
    def validate_overlap(self) -> Self:
        if self.overlap_characters >= self.max_characters:
            raise ValueError("overlap_characters must be smaller than max_characters")
        return self


class RetrievalSettings(ConfigSection):
    vector_top_k: int = Field(default=20, ge=1)
    keyword_top_k: int = Field(default=20, ge=1)
    result_top_k: int = Field(default=10, ge=1)
    rrf_k: int = Field(default=60, ge=1)
    keyword_match: Literal["strict", "layered"] = "layered"


class CrawlSettings(ConfigSection):
    max_depth: int = Field(default=1, ge=0)
    max_pages: int = Field(default=50, ge=1)
    requests_per_second: float = Field(default=1.0, gt=0)
    timeout_seconds: float = Field(default=20.0, gt=0)
    user_agent: str = "ragdb/0.1"
    retry_count: int = Field(default=2, ge=0, le=5)


class RerankSettings(ConfigSection):
    enabled: bool = False
    model: str | None = None
    candidate_count: int = Field(default=20, ge=1)
    batch_size: int = Field(default=4, ge=1)


class OcrSettings(ConfigSection):
    enabled: bool = False
    executable_path: Path | None = None
    languages: str = "chi_sim+eng"
    dpi: int = Field(default=200, ge=72, le=600)


class ChatSettings(ConfigSection):
    provider: Literal["cloud", "local"] = "local"
    cloud_model: str = "gpt-4.1-mini"
    cloud_base_url: str = "https://api.openai.com/v1"
    cloud_api_key: SecretStr | None = None
    cloud_timeout_seconds: float = Field(default=60.0, gt=0)
    local_model: str = "qwen2.5:7b"
    local_base_url: str = "http://127.0.0.1:11434"
    local_timeout_seconds: float = Field(default=120.0, gt=0)
    evidence_limit: int = Field(default=6, ge=1, le=50)
    evidence_character_budget: int = Field(default=12000, ge=500)
    evidence_policy: Literal["guarded", "unfiltered"] = "guarded"
    evidence_min_semantic_score: float | None = Field(default=None, ge=0, le=1)
    history_character_budget: int = Field(default=6000, ge=0)


class AppSettings(BaseSettings):
    """Validated settings for the ragdb application."""

    model_config = SettingsConfigDict(
        env_prefix="RAGDB_",
        env_nested_delimiter="__",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    storage: StorageSettings = Field(default_factory=StorageSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    chunking: ChunkingSettings = Field(default_factory=ChunkingSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    crawl: CrawlSettings = Field(default_factory=CrawlSettings)
    rerank: RerankSettings = Field(default_factory=RerankSettings)
    ocr: OcrSettings = Field(default_factory=OcrSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"


class SafeTomlConfigSettingsSource(TomlConfigSettingsSource):
    """Load TOML settings while refusing secrets stored in the file."""

    def __call__(self) -> dict[str, Any]:
        values = super().__call__()
        embedding = values.get("embedding")
        if isinstance(embedding, dict):
            embedding.pop("cloud_api_key", None)
        chat = values.get("chat")
        if isinstance(chat, dict):
            chat.pop("cloud_api_key", None)
        return values


def load_settings(
    config_path: Path = Path("config.toml"),
    env_file: Path = Path(".env"),
    **overrides: Any,
) -> AppSettings:
    """Load settings with overrides > environment > TOML > defaults."""

    class RuntimeSettings(AppSettings):
        @classmethod
        def settings_customise_sources(
            cls,
            settings_cls: type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
        ) -> tuple[PydanticBaseSettingsSource, ...]:
            return (
                init_settings,
                env_settings,
                dotenv_settings,
                SafeTomlConfigSettingsSource(settings_cls, toml_file=config_path),
                file_secret_settings,
            )

    return RuntimeSettings(_env_file=env_file, **overrides)
