"""Configuration for agent-session-viewer."""

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("agent_session_viewer")

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "agent-session-viewer" / "config.json"


@dataclass
class SessionPath:
    """A configured session path; None preserves the provider's legacy scan depth."""

    path: Path
    recursive: bool | None = None
    deduplicate: bool = False


@dataclass
class ProviderConfig:
    """Per-provider paths and toggles; Codex also supports memory databases."""

    enabled: bool = True
    session_paths: list[SessionPath] = field(default_factory=list)
    include_default: bool = True
    memory_paths: list[Path] = field(default_factory=list)
    include_default_memory: bool = True


@dataclass
class Config:
    providers: dict[str, ProviderConfig] = field(default_factory=dict)
    # Legacy flat config (backwards compat)
    session_paths: list[SessionPath] = field(default_factory=list)
    include_default: bool = True


def load_config(config_path: Path | None = None) -> Config:
    path = config_path or DEFAULT_CONFIG_PATH
    config = Config()

    if path.is_file():
        log.info("Loading config from %s", path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))

            if "providers" in raw:
                for slug, pconf in raw["providers"].items():
                    config.providers[slug] = ProviderConfig(
                        enabled=pconf.get("enabled", True),
                        session_paths=_parse_session_paths(
                            pconf.get("session_paths", []),
                        ),
                        include_default=pconf.get("include_default", True),
                        memory_paths=[
                            Path(p).expanduser() for p in pconf.get("memory_paths", [])
                        ],
                        include_default_memory=pconf.get(
                            "include_default_memory",
                            True,
                        ),
                    )
            else:
                if "session_paths" in raw:
                    config.session_paths = _parse_session_paths(
                        raw["session_paths"],
                    )
                if "include_default" in raw:
                    config.include_default = bool(raw["include_default"])
        except (json.JSONDecodeError, OSError) as e:
            log.warning("Failed to load config from %s: %s", path, e)
    else:
        log.info("No config file at %s, using defaults", path)

    return config


def _parse_session_paths(values: list) -> list[SessionPath]:
    """Accept legacy strings and path objects with optional recursion."""
    paths = []
    for value in values:
        if isinstance(value, str):
            paths.append(SessionPath(Path(value).expanduser()))
        elif isinstance(value, dict):
            raw_path = value.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                log.warning("Ignoring session path object without a valid path")
                continue
            recursive = value.get("recursive", False)
            if not isinstance(recursive, bool):
                log.warning(
                    "Ignoring session path object with non-boolean recursive flag: %s",
                    raw_path,
                )
                continue
            deduplicate = value.get("deduplicate", False)
            if not isinstance(deduplicate, bool):
                log.warning(
                    "Ignoring session path object with non-boolean deduplicate flag: %s",
                    raw_path,
                )
                continue
            paths.append(
                SessionPath(
                    Path(raw_path).expanduser(),
                    recursive,
                    deduplicate,
                )
            )
        else:
            log.warning(
                "Ignoring unsupported session path entry of type %s",
                type(value).__name__,
            )
    return paths


def normalize_session_path(path: Path | SessionPath) -> SessionPath:
    """Normalize paths supplied directly by providers or tests."""
    return path if isinstance(path, SessionPath) else SessionPath(path)


def resolve_provider_paths(
    config: Config,
    provider_slug: str,
    default_paths: list[Path],
) -> list[SessionPath]:
    """Resolve session paths for a specific provider."""
    pconf = config.providers.get(provider_slug)

    if pconf is not None:
        if not pconf.enabled:
            log.info("Provider %s is disabled", provider_slug)
            return []
        paths = list(pconf.session_paths)
        if pconf.include_default:
            if provider_slug == "claude":
                claude_config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
                if claude_config_dir:
                    dp = Path(claude_config_dir) / "projects"
                    log.info(
                        "Including CLAUDE_CONFIG_DIR for %s: %s", provider_slug, dp
                    )
                    paths.append(SessionPath(dp))
                else:
                    for dp in default_paths:
                        log.info("Including default path for %s: %s", provider_slug, dp)
                        paths.append(SessionPath(dp))
            else:
                for dp in default_paths:
                    log.info("Including default path for %s: %s", provider_slug, dp)
                    paths.append(SessionPath(dp))
        return _dedup(paths)

    # No per-provider config — use legacy flat config (claude) or defaults
    if config.session_paths and provider_slug == "claude":
        return _resolve_legacy_paths(config, default_paths)

    # Default: use provider's built-in paths
    if provider_slug == "claude":
        claude_config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
        if claude_config_dir:
            log.info(
                "Including CLAUDE_CONFIG_DIR for %s: %s/projects",
                provider_slug,
                claude_config_dir,
            )
            return _dedup([SessionPath(Path(claude_config_dir) / "projects")])
    for dp in default_paths:
        log.info("Including default path for %s: %s", provider_slug, dp)
    return _dedup([SessionPath(p) for p in default_paths])


def _resolve_legacy_paths(
    config: Config,
    default_paths: list[Path],
) -> list[SessionPath]:
    paths = list(config.session_paths)
    if config.include_default:
        claude_config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
        if claude_config_dir:
            paths.append(SessionPath(Path(claude_config_dir) / "projects"))
        else:
            paths.extend(SessionPath(p) for p in default_paths)
    elif os.environ.get("CLAUDE_CONFIG_DIR"):
        log.info(
            "CLAUDE_CONFIG_DIR is set but include_default is false, skipping",
        )
    return _dedup(paths)


def _dedup(paths: list[Path | SessionPath]) -> list[SessionPath]:
    seen: set[Path] = set()
    deduped: list[SessionPath] = []
    for path in paths:
        spec = normalize_session_path(path)
        resolved = spec.path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            deduped.append(spec)
    for spec in deduped:
        p = spec.path
        if p.is_dir():
            log.info("Scanning session path: %s", p)
        elif p.is_file():
            log.info("Using session file: %s", p)
        else:
            log.warning("Session path does not exist: %s", p)
    return deduped
