from pydantic import Field, field_validator
from pydantic_settings import BaseSettings


class FeatureFlags(BaseSettings):
    mvp_components: bool = False
    # Coded agents & apps: the UI shows them only when the API serves them (same switch as api/coded_apps.py).
    coded_apps: bool = Field(default=False, validation_alias="CODED_APPS_ENABLED")

    @field_validator("coded_apps", mode="before")
    @classmethod
    def _read_like_the_api(cls, value) -> bool:
        # Never fails: a blank or odd value must not stop the backend from starting.
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    class Config:
        env_prefix = "AGENTCORE_FEATURE_"


FEATURE_FLAGS = FeatureFlags()
