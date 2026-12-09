"""Runtime paths and model configuration.

Secrets live only in ``paperlens/config/*.json`` files (``api_models.json``
for model providers, ``api_keys.json`` for literature-discovery sources; each
created from the matching ``*.example.json``). Key values are never read from
environment variables and never returned by the API.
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
# Venue registry for discovery (docs/DESIGN_DISCOVERY.md §6.1): the committed
# bootstrap/catalog plus an optional user extension (config/*.local.json is
# gitignored and may be absent).
VENUE_REGISTRY_PATH = BACKEND_DIR / "seed" / "venues.json"
VENUE_LOCAL_PATH = Path(
    os.environ.get(
        "PAPERLENS_VENUE_LOCAL", PROJECT_DIR / "config" / "venues.local.json"
    )
)

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


# DBLP local index (docs/DESIGN_DISCOVERY.md §6.2): built from the official
# dump — the only DBLP route that is not behind Anubis. The index lives in the
# cache dir; the downloaded dump is deleted after a successful build. Default
# scope is ``all`` (GBs, still one machine-friendly sqlite file): the venue
# registry itself is generated from the index, so filtering by registry keys
# first would be circular, and Regime B gets full-dump title search for free.
# ``catalog`` prunes to the registry's venue keys (tens of MB).
DBLP_DUMP_URL = (
    os.environ.get("PAPERLENS_DBLP_DUMP_URL", "").strip()
    or "https://dblp.org/xml/dblp.xml.gz"
)
DBLP_MAX_AGE_DAYS = _env_int("PAPERLENS_DBLP_MAX_AGE_DAYS", 30)
# First start (or an index older than MAX_AGE_DAYS): fetch the dump and build
# in a background process while discovery serves without DBLP. Set 0 to
# disable (tests set this).
DBLP_AUTO_REFRESH = (
    os.environ.get("PAPERLENS_DBLP_AUTO_REFRESH", "").strip().lower()
    not in {"0", "false", "no"}
)
DBLP_INDEX_SCOPE = (
    os.environ.get("PAPERLENS_DBLP_INDEX_SCOPE", "").strip() or "all"
)
DBLP_DUMP_PATH = DATA_DIR / "tmp" / "dblp.xml.gz"
DBLP_INDEX_PATH = CACHE_DIR / "dblp" / "index.sqlite"

# Discovery pipeline (docs/DESIGN_DISCOVERY.md §8.3): "v2" adds the DBLP
# enumerate skeleton, the enrichment cascade and the batched Selector; "legacy"
# keeps the phase-0 source set without enrichment.
DISCOVERY_PIPELINE = (
    os.environ.get("PAPERLENS_DISCOVERY_PIPELINE", "").strip().lower() or "v2"
)
# Wall-clock budget per search job (§13, 均衡模式): a stage that cannot finish
# inside the remaining time is skipped and recorded in result.funnel.
DISCOVERY_DEADLINE_SECONDS = _env_int("PAPERLENS_DISCOVERY_DEADLINE_SECONDS", 120)
# Optional override of the per-mode Selector rerank cap (quick/balanced 40,
# deep 80; docs §12). 0 keeps the per-mode caps.
DISCOVERY_TOPN = _env_int("PAPERLENS_DISCOVERY_TOPN", 0)
# paper_enrich_cache TTL (§6.4).
ENRICH_CACHE_TTL_DAYS = _env_int("PAPERLENS_ENRICH_CACHE_TTL_DAYS", 30)
# Bucketing before the Selector (§14.7-B): the api_models.json task key for the
# light bucketing model (e.g. the ``subquery`` entry). Empty = no bucketing,
# every candidate goes to the Selector as before.
BUCKET_PROVIDER = os.environ.get("PAPERLENS_BUCKET_PROVIDER", "").strip()
# Crawler/Follow-Up sub-query model (§8.4/§14.6): the api_models.json task key
# of the light sub-query model. Defaults to the ``subquery`` entry; if that key
# is not configured the agent loop silently falls back to the single-query flow.
CRAWLER_PROVIDER = os.environ.get("PAPERLENS_CRAWLER_PROVIDER", "subquery").strip() or "subquery"
# Selector few-shot examples from the discovery_feedback table (§17-10):
# the most recent N relevant/not_relevant rows. 0 disables the feature;
# invalid values fall back to the default rather than raising at import.
try:
    FEEDBACK_FEWSHOT = max(0, int(os.environ.get("PAPERLENS_FEEDBACK_FEWSHOT", "12").strip() or "12"))
except ValueError:
    FEEDBACK_FEWSHOT = 12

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

# Optional API keys / contact address for literature discovery sources (§12):
# read ONLY from config/api_keys.json (create from api_keys.example.json),
# never from the environment. Keys: ``openalex`` / ``semantic_scholar``;
# ``contact_email`` opts into the polite pools (OpenAlex / Crossref mailto;
# Unpaywall requires it). Anonymous OpenAlex gets a small daily per-IP
# budget; anonymous S2 is rate-limited. A missing file/entry or empty
# string -> anonymous / no contact address.
SEARCH_API_KEYS_PATH = PROJECT_DIR / "config" / "api_keys.json"


def _load_search_api_keys(path: Path = SEARCH_API_KEYS_PATH) -> dict[str, str]:
    """Best-effort read of the key file; any problem -> {} (all anonymous)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(key).strip(): str(value).strip()
        for key, value in data.items()
        if isinstance(value, str) and value.strip()
    }


_SEARCH_API_KEYS = _load_search_api_keys()
OPENALEX_API_KEY = _SEARCH_API_KEYS.get("openalex", "")
SEMANTIC_SCHOLAR_API_KEY = _SEARCH_API_KEYS.get("semantic_scholar", "")
# Polite-pool contact address (OpenAlex / Crossref mailto; Unpaywall requires it).
CONTACT_EMAIL = _SEARCH_API_KEYS.get("contact_email", "")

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
