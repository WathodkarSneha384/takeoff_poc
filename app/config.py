"""Runtime settings, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()


def _provider() -> str:
    """AI reading is optional. Anything other than a known provider with its key set means 'off',
    so a typo or a key without credit can never stop a drawing from being read."""
    v = (os.getenv("TAKEOFF_VISION_PROVIDER", "none") or "none").strip().lower()
    keys = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}
    if v == "mock":
        return v
    if v not in keys or not os.getenv(keys[v], "").strip():
        return "none"
    return v


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("TAKEOFF_DATA_DIR", "./data")).resolve())
    vision_provider: str = field(default_factory=lambda: _provider())
    vision_model: str = field(default_factory=lambda: os.getenv("TAKEOFF_VISION_MODEL", ""))
    dxf_units_per_m: float = field(default_factory=lambda: float(os.getenv("TAKEOFF_DXF_UNITS_PER_M", "1000")))
    oda_converter: str = field(default_factory=lambda: os.getenv("ODA_CONVERTER_PATH", ""))
    solver_webhook: str = field(default_factory=lambda: os.getenv("SOLVER_WEBHOOK_URL", ""))
    solver_token: str = field(default_factory=lambda: os.getenv("SOLVER_API_TOKEN", ""))

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def render_dir(self) -> Path:
        return self.data_dir / "renders"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def db_url(self) -> str:
        return os.getenv("TAKEOFF_DB_URL", f"sqlite:///{self.data_dir / 'takeoff.db'}")

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.upload_dir, self.render_dir, self.export_dir):
            d.mkdir(parents=True, exist_ok=True)


settings = Settings()
