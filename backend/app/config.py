"""Runtime paths and model configuration.

Secrets live only in ``paperlens/config/api_models.json`` (created from
``api_models.example.json``) or in environment variables. None of them are ever
returned by the API.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent
ROOT_DIR = PROJECT_DIR.parent

DATA_DIR = Path(os.environ.get("PAPERLENS_DATA_DIR", PROJECT_DIR / "data")).resolve()
DB_PATH = DATA_DIR / "paperlens.db"
PAPERS_DIR = DATA_DIR / "papers"
FIGURES_DIR = DATA_DIR / "figures"
NOTE_ASSETS_DIR = DATA_DIR / "note_assets"
TMP_DIR = DATA_DIR / "tmp"
CACHE_DIR = DATA_DIR / "cache"
EXPORTS_DIR = DATA_DIR / "exports"
BACKUPS_DIR = DATA_DIR / "backups"

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
SEED_SIGMOD_PATH = BACKEND_DIR / "seed" / "sigmod2026.json"
CCF_CATALOG_PATH = BACKEND_DIR / "seed" / "ccf2026.json"

SURVEY_PATH = Path(
    os.environ.get(
        "PAPERLENS_SURVEY",
        ROOT_DIR / "2026年六大会议LLM-Agent论文调研.md",
    )
)
SIGMOD_DIR = Path(os.environ.get("PAPERLENS_SIGMOD_DIR", ROOT_DIR / "SIGMOD2026"))

# Bundled demo survey used when the default survey file is absent (fresh clone).
SAMPLE_SURVEY_PATH = BACKEND_DIR / "seed" / "sample_survey.md"

MODEL_CONFIG_PATH = Path(
    os.environ.get("PAPERLENS_MODEL_CONFIG", PROJECT_DIR / "config" / "api_models.json")
)

MAX_PDF_BYTES = 100 * 1024 * 1024
PDF_TITLE_MATCH_THRESHOLD = 0.45

# Optional contact address for polite open-access APIs (OpenAlex / Unpaywall).
# Without it Unpaywall is skipped and OpenAlex uses its anonymous pool.
CONTACT_EMAIL = os.environ.get("PAPERLENS_CONTACT_EMAIL", "").strip()

# Optional API keys for literature discovery sources.
# Anonymous OpenAlex gets a small daily per-IP budget; anonymous S2 is rate-limited.
OPENALEX_API_KEY = os.environ.get("PAPERLENS_OPENALEX_API_KEY", "").strip()
SEMANTIC_SCHOLAR_API_KEY = os.environ.get(
    "PAPERLENS_SEMANTIC_SCHOLAR_API_KEY", ""
).strip()

ALLOWED_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:8765",
    "http://localhost:8765",
]


def ensure_dirs() -> None:
    for path in (
        DATA_DIR,
        PAPERS_DIR,
        FIGURES_DIR,
        NOTE_ASSETS_DIR,
        TMP_DIR,
        CACHE_DIR,
        EXPORTS_DIR,
        BACKUPS_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def load_model_config(redact: bool = True) -> dict[str, Any]:
    """Load model config, optionally hiding API keys.

    Missing config is not fatal: browsing the library works without an LLM.
    """
    if not MODEL_CONFIG_PATH.exists():
        return {"models": {}, "config_path": str(MODEL_CONFIG_PATH), "configured": False}

    with MODEL_CONFIG_PATH.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)

    models = raw.get("models", {})
    result: dict[str, Any] = {
        "config_path": str(MODEL_CONFIG_PATH),
        "configured": bool(models),
        "models": {},
    }
    for name, cfg in models.items():
        item = {
            "display_name": cfg.get("display_name", name),
            "model": cfg.get("model"),
            "api_base": cfg.get("api_base"),
            "vision": bool(cfg.get("vision", False)),
            "max_tokens": cfg.get("max_tokens"),
            "provider": cfg.get("provider"),
            "configured": bool(cfg.get("api_key")),
        }
        if not redact:
            item["api_key"] = cfg.get("api_key")
            item["extra_params"] = cfg.get("extra_params", {})
        result["models"][name] = item
    return result
