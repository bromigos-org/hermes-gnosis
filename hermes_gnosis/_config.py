"""Config handling for the gnosis memory provider.

Mirrors the mem0 plugin's config pattern:

- Secrets live in the environment (``$HERMES_HOME/.env`` is loaded by hermes):
    GNOSIS_SERVICE_TOKEN — bearer token for the gnosis service (preferred
                           over any plaintext ``gnosis_token`` in gnosis.json)

- Behavioral settings live in ``$HERMES_HOME/gnosis.json`` (written by
  ``hermes memory setup`` via ``save_config()``):
    gnosis_url    — base URL of the gnosis service (e.g. https://gnosis.local)
    user_id       — canonical user identifier (default: "hermes-user")
    agent_id      — agent identifier (default: "hermes")
    tenant_id     — gnosis tenant (default: "nolgia")
    timeout       — request timeout in seconds for reads (default: 10)
    add_timeout   — request timeout for extraction-mode adds (default: 30)
    recall_mode   — source for per-turn injected recall: "context" (full
                    gnosis read pipeline via /v1/memory/context, default) or
                    "search" (raw vector search)
    space_id      — the space this agent writes and recalls (default: "hermes")
    visibility    — scope visibility for the own space (default: "private_user")
    read_spaces   — extra spaces searched read-only at recall time and by
                    gnosis_search, e.g. another assistant's memory or a
                    knowledge base. A list of objects:
                    {"space_id": "vector", "user_id": "operator",
                     "label": "VECTOR's memory", "limit": 3,
                     "agent_id"?, "visibility"?}. Never written to.
    company_spaces — memory kept apart per company (one assistant serving
                    several companies): {"<company slug>": {"space_id",
                    "user_id"?, "agent_id"?, "visibility"?, "read_spaces"?}}.
                    A session whose id names a company (see
                    session_company_pattern) writes and recalls only that
                    company's space and searches only its read_spaces; a
                    session naming a company not listed here keeps no memory
                    at all. A session naming none uses the settings above.
    session_company_pattern — the regex, matched against the session id,
                    whose first group is the company's slug (default
                    ``-c-([a-z0-9][a-z0-9-]{0,62})$``).

``gnosis_url`` may carry a path prefix (e.g. a policy proxy such as
``http://gnosis-gate:8080/gate``); requests go to ``<gnosis_url>/v1/...``.

Matching GNOSIS_URL / GNOSIS_USER_ID / GNOSIS_AGENT_ID / GNOSIS_TENANT_ID /
GNOSIS_TIMEOUT / GNOSIS_ADD_TIMEOUT / GNOSIS_RECALL_MODE env vars are read as
defaults; gnosis.json overrides them (except the token, where the env var wins).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

CONFIG_FILENAME = "gnosis.json"

DEFAULT_USER_ID = "hermes-user"
DEFAULT_AGENT_ID = "hermes"
DEFAULT_TENANT_ID = "nolgia"
DEFAULT_SPACE_ID = "hermes"
DEFAULT_VISIBILITY = "private_user"
DEFAULT_TIMEOUT = 10.0
DEFAULT_ADD_TIMEOUT = 30.0
# How a session id names its company: the BRODEC bridge ends a company
# conversation's session id with "-c-<slug>".
DEFAULT_SESSION_COMPANY_PATTERN = r"-c-([a-z0-9][a-z0-9-]{0,62})$"
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_SPACE_KEYS = ("space_id", "user_id", "agent_id", "visibility")
_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

# Per-turn injected recall source: "context" runs gnosis's full read pipeline
# (/v1/memory/context); "search" is the legacy raw vector top-k.
DEFAULT_RECALL_MODE = "context"

TOKEN_ENV_VAR = "GNOSIS_SERVICE_TOKEN"


def get_hermes_home() -> Path:
    """Resolve the active HERMES_HOME, inside or outside a hermes process."""
    try:  # pragma: no cover - hermes runtime only
        from hermes_constants import get_hermes_home as _ghh  # type: ignore
        return Path(_ghh())
    except ImportError:
        return Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()


def _as_float(value: Any, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _read_spaces(value: Any) -> List[Dict[str, Any]]:
    """Keep only well-formed read-space entries (a dict with a space_id)."""
    if not isinstance(value, list):
        return []
    return [dict(v) for v in value
            if isinstance(v, dict) and isinstance(v.get("space_id"), str) and v["space_id"]]


def _company_spaces(value: Any) -> Dict[str, Dict[str, Any]]:
    """Keep only well-formed company entries: a company slug mapped to an
    object with a non-empty space_id. Unknown keys are dropped; read_spaces
    is held to the same shape as the top-level one."""
    if not isinstance(value, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for slug, entry in value.items():
        if not (isinstance(slug, str) and _SLUG_RE.match(slug) and isinstance(entry, dict)):
            continue
        space = entry.get("space_id")
        if not (isinstance(space, str) and space):
            continue
        kept = {k: entry[k] for k in _SPACE_KEYS if isinstance(entry.get(k), str) and entry[k]}
        kept["read_spaces"] = _read_spaces(entry.get("read_spaces"))
        # The company's own service token, by the env var that holds it (never the token itself).
        token_env = entry.get("token_env")
        if isinstance(token_env, str) and _ENV_RE.match(token_env):
            kept["token_env"] = token_env
        out[slug] = kept
    return out


def _pattern(value: Any) -> str:
    """The session-company regex, or the default when it is missing, does
    not compile or has no group to take the slug from."""
    if isinstance(value, str) and value:
        try:
            if re.compile(value).groups >= 1:
                return value
        except re.error:
            pass
    return DEFAULT_SESSION_COMPANY_PATTERN


def load_config() -> Dict[str, Any]:
    """Load config from env vars, with $HERMES_HOME/gnosis.json overrides.

    Environment variables provide defaults; gnosis.json (if present)
    overrides individual non-empty keys. The service token is special:
    GNOSIS_SERVICE_TOKEN in the environment always wins over a plaintext
    ``gnosis_token`` stored in gnosis.json.
    """
    config: Dict[str, Any] = {
        "gnosis_url": os.environ.get("GNOSIS_URL", ""),
        "gnosis_token": os.environ.get(TOKEN_ENV_VAR, ""),
        "agent_id": os.environ.get("GNOSIS_AGENT_ID", DEFAULT_AGENT_ID),
        "tenant_id": os.environ.get("GNOSIS_TENANT_ID", DEFAULT_TENANT_ID),
        "timeout": _as_float(os.environ.get("GNOSIS_TIMEOUT"), DEFAULT_TIMEOUT),
        "add_timeout": _as_float(os.environ.get("GNOSIS_ADD_TIMEOUT"), DEFAULT_ADD_TIMEOUT),
        "recall_mode": os.environ.get("GNOSIS_RECALL_MODE", DEFAULT_RECALL_MODE),
        "space_id": os.environ.get("GNOSIS_SPACE_ID", DEFAULT_SPACE_ID),
        "visibility": os.environ.get("GNOSIS_VISIBILITY", DEFAULT_VISIBILITY),
        "read_spaces": [],
    }
    # Only carry user_id when the operator explicitly configured one, so
    # initialize() can fall back to the gateway-native id from kwargs
    # (same semantics as the mem0 plugin).
    env_user_id = os.environ.get("GNOSIS_USER_ID")
    if env_user_id:
        config["user_id"] = env_user_id

    config_path = get_hermes_home() / CONFIG_FILENAME
    if config_path.exists():
        try:
            file_cfg = json.loads(config_path.read_text(encoding="utf-8"))
            config.update({k: v for k, v in file_cfg.items()
                           if v is not None and v != ""})
        except Exception:
            pass

    # Env token is preferred over any plaintext token persisted in the file.
    env_token = os.environ.get(TOKEN_ENV_VAR)
    if env_token:
        config["gnosis_token"] = env_token

    config["read_spaces"] = _read_spaces(config.get("read_spaces"))
    config["company_spaces"] = _company_spaces(config.get("company_spaces"))
    config["session_company_pattern"] = _pattern(config.get("session_company_pattern"))
    config["timeout"] = _as_float(config.get("timeout"), DEFAULT_TIMEOUT)
    config["add_timeout"] = _as_float(config.get("add_timeout"), DEFAULT_ADD_TIMEOUT)
    return config


def save_config_file(values: Dict[str, Any], hermes_home: str) -> None:
    """Persist non-secret config to $HERMES_HOME/gnosis.json (merge-update)."""
    config_path = Path(hermes_home) / CONFIG_FILENAME
    existing: Dict[str, Any] = {}
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    existing.update(values)
    # Never persist the secret token to the JSON file.
    existing.pop("gnosis_token", None)
    try:  # pragma: no cover - hermes runtime only
        from utils import atomic_json_write  # type: ignore
        atomic_json_write(config_path, existing, mode=0o600)
    except ImportError:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        try:
            os.chmod(config_path, 0o600)
        except OSError:
            pass
