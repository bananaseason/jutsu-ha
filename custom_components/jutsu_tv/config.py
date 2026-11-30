"""Runtime configuration: dataclasses with defaults, strict validation of a plain dict.

The integration assembles the dict from the config entry (options, subentries, computed paths) and calls
:func:`from_dict`; every component then reads ``cfg.tracker.<field>`` and friends. Unknown keys and values of the
wrong type are rejected with a message that names the key.
"""

from __future__ import annotations

import re
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, get_args, get_origin

from .const import (
    LOCALES,
    METHOD_AUTO,
    METHOD_CAST,
    METHOD_DLNA,
    METHOD_PLAY_MEDIA,
    METHOD_WEBOS_BROWSER,
    METHODS,
    QUALITIES,
)

STREAM_MODES = ("proxy", "direct")
ARTWORK_PROVIDERS = ("anilist", "kitsu", "jutsu")
RESOLVED_METHODS = (METHOD_DLNA, METHOD_CAST, METHOD_WEBOS_BROWSER, METHOD_PLAY_MEDIA)
_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_]*")

__all__ = ["LOCALES", "QUALITIES"]


class ConfigError(Exception):
    """Invalid or missing configuration. The message names the key and the accepted values."""


@dataclass(slots=True)
class ServiceConfig:
    public_url: str = "http://127.0.0.1:8123"  # base of the stream / artwork URLs a TV fetches
    locale: str = "ru"
    db_file: Path = Path("jutsu_tv/state.db")


@dataclass(slots=True)
class JutsuConfig:
    profile_dir: Path = Path("jutsu_tv/profile")
    user_agent: str = "Mozilla/5.0"
    min_interval_s: float = 1.0
    default_quality: int = 1080


@dataclass(slots=True)
class TargetConfig:
    """One TV or player the episodes can be sent to (a ``target`` subentry of the config entry)."""

    key: str  # immutable id stored with sessions and settings
    name: str  # shown in replies and selectors («Включаю на {name}»)
    media_player: str  # entity id of the TV
    in_phrase: str = ""  # «в гостиной»: how replies say "on this TV"; empty = ``name``
    words: list[str] = field(
        default_factory=list
    )  # command words that pick this TV («гостиной», «living room»)
    method: str = METHOD_AUTO  # auto | dlna | cast | webos_browser | play_media
    methods: list[str] = field(
        default_factory=list
    )  # resolved, in order of preference; empty = from ``method``
    platform: str = ""  # integration of the media player entity; only used to resolve ``methods``
    dlna_udn: str = ""  # UPnP device name of the renderer, learnt at setup
    dlna_location: str = ""  # manual override of the renderer's description URL
    power_entity: str = ""  # entity that says whether the TV is really on; empty = ``media_player``
    turn_on: bool = True  # call ``media_player.turn_on`` when the TV entity is off, then wait for it
    before_start_script: str = ""  # script entity called (and waited for) before every start
    lg_leave_browser: bool = True  # webOS: take the TV's browser off the screen before a DLNA start
    lg_home_app: str = ""  # webOS: app opened when the browser player stops; empty = none
    lg_app: bool = True  # webOS: hand episodes to the Jutsu app on the TV while it is installed
    default: bool = False  # the TV used when a command names none


@dataclass(slots=True)
class PlaybackConfig:
    stream_mode: str = "proxy"
    open_timeout_s: float = 25
    prepare_timeout_s: float = 20


@dataclass(slots=True)
class TrackerConfig:
    poll_interval_s: float = 5
    save_interval_s: float = 60
    watched_ratio: float = 0.9
    resume_min_s: int = 30
    resume_rewind_s: int = 5
    autoplay: bool = True
    skip_opening: bool = False  # default of «Пропускать опенинги»; the runtime toggle lives in the database
    skip_ending: bool = False  # default of «Пропускать эндинги»
    autoplay_countdown_s: float = 0
    end_margin_s: int = 3
    next_grace_s: float = 15  # TV-side playlist: how long the renderer gets to switch to the queued next


@dataclass(slots=True)
class AuthConfig:
    relogin_backoff_max_s: float = 600


@dataclass(slots=True)
class NotifyConfig:
    check_interval_min: int = 30
    quiet_hours: list[str] = field(default_factory=lambda: ["00:00", "08:00"])
    digest_time: str = "08:00"


@dataclass(slots=True)
class ArtworkConfig:
    provider_order: list[str] = field(default_factory=lambda: list(ARTWORK_PROVIDERS))
    cache_days: int = 30
    prefer_banner_for_hero: bool = True
    llm_per_run: int = 20  # LLM questions per ratings backfill run (one per title that nothing else matched)
    retry_days: int = (
        7  # a title whose AniList search found nothing is not searched again by the backfill for this long
    )
    lazy_max: int = 8  # catalogue / search cards resolved on demand per request (no LLM)


@dataclass(slots=True)
class ResolverConfig:
    """LLM-assisted anime title resolution."""

    enabled: bool = True  # false = fuzzy matching and the numbered list only, no LLM, no alias cache
    agent_id: str = ""  # conversation agent entity asked through ``conversation.process`` ("" = none)
    llm_url: str = ""  # optional OpenAI-compatible chat/completions URL, used when the conversation agent fails ("" = none)
    llm_model: str = ""  # model name sent to llm_url
    sure_threshold: int = (
        92  # best fuzzy score (0..100) that, with a gap of 8 to the runner-up, skips the LLM
    )
    top_n: int = 15  # candidates shown to the LLM
    timeout_s: float = 8  # hard limit for the whole LLM step; on timeout the numbered list is shown


@dataclass(slots=True)
class LibraryConfig:
    sync_time: str = (
        "04:00"  # local time of the daily watched-marks sync (done by the first watcher pass after it)
    )
    max_per_run: int = 40  # anime pages fetched per sync run (followed first, then recent, then "my anime")
    mylist_pages: int = 5  # catalogue pages walked to find the "my anime" marks; 0 = do not look


@dataclass(slots=True)
class RecommendConfig:
    """AI recommendations."""

    enabled: bool = True  # false = no «порекомендуй», no «Для тебя» row, no AniList discovery requests
    default_query: str = "что посмотреть"  # the daily request that feeds the recommendations row
    limit: int = 5  # picks per message / «ещё»
    ha_limit: int = 10  # titles of the recommendations row
    refresh_hours: int = 24  # the recommendations row is rebuilt this often (watcher loop)
    max_site_lookups: int = 8  # jut.su searches one recommendation may spend on unmapped titles (then cached)
    llm_timeout_s: float = 25  # the recommender's LLM calls are longer than a title question


@dataclass(slots=True)
class Config:
    service: ServiceConfig = field(default_factory=ServiceConfig)
    jutsu: JutsuConfig = field(default_factory=JutsuConfig)
    playback: PlaybackConfig = field(default_factory=PlaybackConfig)
    tracker: TrackerConfig = field(default_factory=TrackerConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    artwork: ArtworkConfig = field(default_factory=ArtworkConfig)
    resolver: ResolverConfig = field(default_factory=ResolverConfig)
    library: LibraryConfig = field(default_factory=LibraryConfig)
    recommend: RecommendConfig = field(default_factory=RecommendConfig)
    targets: list[TargetConfig] = field(default_factory=list)
    path: Path | None = None

    @property
    def default_target(self) -> TargetConfig | None:
        """The TV used when a command names none (None while no TV is configured)."""
        return next((t for t in self.targets if t.default), self.targets[0] if self.targets else None)

    def target(self, key: str) -> TargetConfig | None:
        return next((t for t in self.targets if t.key == key), None)


#: Platforms whose ``media_player`` cannot open a video link but whose TVs usually are DLNA renderers.
DLNA_FIRST_PLATFORMS = frozenset({"samsungtv", "braviatv"})


def methods_for(platform: str | None, method: str = METHOD_AUTO) -> list[str]:
    """Playback methods to try for a TV, best first.

    ``auto`` follows the platform of the media player entity: Chromecast casts; webOS opens a DLNA renderer and falls
    back to the TV's browser; a generic DLNA renderer uses DLNA; Samsung and Sony Bravia (whose own players only tune
    channels and launch apps) try DLNA, then a plain ``play_media``; anything else uses ``play_media``. An explicit
    method is used as it is (DLNA on webOS still keeps the browser as its fallback).
    """
    if method == METHOD_AUTO:
        if platform == "cast":
            return [METHOD_CAST]
        if platform == "webostv":
            return [METHOD_DLNA, METHOD_WEBOS_BROWSER]
        if platform == "dlna_dmr":
            return [METHOD_DLNA]
        if platform in DLNA_FIRST_PLATFORMS:
            return [METHOD_DLNA, METHOD_PLAY_MEDIA]
        return [METHOD_PLAY_MEDIA]
    if method == METHOD_DLNA and platform == "webostv":
        return [METHOD_DLNA, METHOD_WEBOS_BROWSER]
    return [method]


# --- loading -----------------------------------------------------------------------------------------------------


def _coerce(name: str, value: Any, typ: Any) -> Any:
    origin = get_origin(typ)
    if origin is not None and type(None) in get_args(typ):  # Optional[X]
        if value is None:
            return None
        typ = next(t for t in get_args(typ) if t is not type(None))
        origin = get_origin(typ)
    if typ is Path:
        if not isinstance(value, str):
            raise ConfigError(f"{name}: expected a path string, got {value!r}")
        return Path(value).expanduser()
    if typ is bool:
        if not isinstance(value, bool):
            raise ConfigError(f"{name}: expected true/false, got {value!r}")
        return value
    if typ is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{name}: expected an integer, got {value!r}")
        return value
    if typ is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{name}: expected a number, got {value!r}")
        return float(value)
    if typ is str:
        if not isinstance(value, str):
            raise ConfigError(f"{name}: expected a string, got {value!r}")
        return value
    if origin is list or typ is list:
        if not isinstance(value, list):
            raise ConfigError(f"{name}: expected a list, got {value!r}")
        args = get_args(typ)
        if args and is_dataclass(args[0]):
            return [_coerce(f"{name}[{i}]", item, args[0]) for i, item in enumerate(value)]
        return list(value)
    if is_dataclass(typ):
        if not isinstance(value, dict):
            raise ConfigError(f"{name}: expected a table, got {value!r}")
        return _build(typ, value, name)
    return value  # pragma: no cover - no other field types in the schema


def _build(cls: type, data: dict[str, Any], prefix: str) -> Any:
    known = {f.name: f for f in fields(cls)}
    unknown = sorted(set(data) - set(known))
    if unknown:
        raise ConfigError(
            f"{prefix}: unknown key(s) {', '.join(unknown)}; allowed: {', '.join(sorted(known))}"
        )
    required = [f.name for f in fields(cls) if f.default is MISSING and f.default_factory is MISSING]
    if missing := [name for name in required if name not in data]:
        raise ConfigError(f"{prefix}: missing key(s) {', '.join(missing)}")
    kwargs: dict[str, Any] = {}
    for key, value in data.items():
        f = known[key]
        kwargs[key] = _coerce(f"{prefix}.{key}", value, f.type)
    return cls(**kwargs)


def _resolve_types(cls: type) -> None:
    """Replace string annotations (from ``from __future__ import annotations``) with real types."""
    import typing

    hints = typing.get_type_hints(cls)
    for f in fields(cls):
        f.type = hints[f.name]
        if is_dataclass(f.type):
            _resolve_types(f.type)


_resolve_types(Config)


def from_dict(data: dict[str, Any], path: Path | None = None) -> Config:
    """Build and validate a :class:`Config` from a plain dict."""
    if "path" in data:
        raise ConfigError("top level: 'path' is not a config key")
    cfg: Config = _build(Config, data, "config")
    cfg.path = path
    _resolve_targets(cfg)
    validate(cfg)
    return cfg


def _resolve_targets(cfg: Config) -> None:
    """Fill the playback methods from ``method`` + ``platform`` and make the first TV the default when none is."""
    for spec in cfg.targets:
        if not spec.methods:
            spec.methods = methods_for(spec.platform or None, spec.method)
    if cfg.targets and not any(t.default for t in cfg.targets):
        cfg.targets[0].default = True


def validate(cfg: Config) -> None:
    def check(cond: bool, msg: str) -> None:
        if not cond:
            raise ConfigError(msg)

    s, j, p, t, n = cfg.service, cfg.jutsu, cfg.playback, cfg.tracker, cfg.notify
    check(
        s.public_url.startswith(("http://", "https://")),
        "service.public_url: must start with http:// or https://",
    )
    check(s.locale in LOCALES, f"service.locale: {s.locale!r} is not one of {LOCALES}")
    check(j.min_interval_s >= 0, "jutsu.min_interval_s: must be >= 0")
    check(
        j.default_quality in QUALITIES,
        f"jutsu.default_quality: {j.default_quality} is not one of {QUALITIES}",
    )
    check(
        p.stream_mode in STREAM_MODES, f"playback.stream_mode: {p.stream_mode!r} is not one of {STREAM_MODES}"
    )
    check(p.open_timeout_s > 0, "playback.open_timeout_s: must be > 0")
    check(p.prepare_timeout_s > 0, "playback.prepare_timeout_s: must be > 0")
    check(t.poll_interval_s > 0, "tracker.poll_interval_s: must be > 0")
    check(t.save_interval_s >= t.poll_interval_s, "tracker.save_interval_s: must be >= poll_interval_s")
    check(0 < t.watched_ratio <= 1, "tracker.watched_ratio: must be in (0, 1]")
    check(t.resume_min_s >= 0 and t.resume_rewind_s >= 0, "tracker.resume_*: must be >= 0")
    check(t.autoplay_countdown_s >= 0, "tracker.autoplay_countdown_s: must be >= 0")
    check(n.check_interval_min > 0, "notify.check_interval_min: must be > 0")
    check(
        len(n.quiet_hours) == 2 and all(_is_hhmm(x) for x in n.quiet_hours),
        f'notify.quiet_hours: expected ["HH:MM", "HH:MM"], got {n.quiet_hours!r}',
    )
    check(_is_hhmm(n.digest_time), f"notify.digest_time: expected HH:MM, got {n.digest_time!r}")
    check(cfg.auth.relogin_backoff_max_s >= 0, "auth.relogin_backoff_max_s: must be >= 0")
    a = cfg.artwork
    check(
        bool(a.provider_order) and all(p in ARTWORK_PROVIDERS for p in a.provider_order),
        f"artwork.provider_order: expected a non-empty list of {ARTWORK_PROVIDERS}, got {a.provider_order!r}",
    )
    check(a.cache_days >= 1, "artwork.cache_days: must be >= 1")
    check(0 <= a.llm_per_run <= 200, f"artwork.llm_per_run: {a.llm_per_run} is not in 0..200")
    check(a.retry_days >= 1, "artwork.retry_days: must be >= 1")
    check(0 <= a.lazy_max <= 30, f"artwork.lazy_max: {a.lazy_max} is not in 0..30")
    r = cfg.resolver
    check(50 <= r.sure_threshold <= 100, f"resolver.sure_threshold: {r.sure_threshold} is not in 50..100")
    check(2 <= r.top_n <= 50, f"resolver.top_n: {r.top_n} is not in 2..50")
    check(r.timeout_s > 0, "resolver.timeout_s: must be > 0")
    check(
        r.llm_url == "" or r.llm_url.startswith(("http://", "https://")),
        "resolver.llm_url: must be empty or start with http(s)://",
    )
    rec = cfg.recommend
    check(1 <= rec.limit <= 10, f"recommend.limit: {rec.limit} is not in 1..10")
    check(1 <= rec.ha_limit <= 20, f"recommend.ha_limit: {rec.ha_limit} is not in 1..20")
    check(rec.refresh_hours >= 1, "recommend.refresh_hours: must be >= 1")
    check(rec.max_site_lookups >= 0, "recommend.max_site_lookups: must be >= 0")
    check(rec.llm_timeout_s > 0, "recommend.llm_timeout_s: must be > 0")
    check(bool(rec.default_query.strip()), "recommend.default_query: must not be empty")
    lib = cfg.library
    check(_is_hhmm(lib.sync_time), f"library.sync_time: expected HH:MM, got {lib.sync_time!r}")
    check(lib.max_per_run >= 0, "library.max_per_run: must be >= 0")
    check(lib.mylist_pages >= 0, "library.mylist_pages: must be >= 0")
    _validate_targets(cfg.targets, check)


def _validate_targets(targets: list[TargetConfig], check: Any) -> None:
    keys: set[str] = set()
    for i, spec in enumerate(targets):
        where = f"targets[{i}]"
        check(bool(_KEY_RE.fullmatch(spec.key)), f"{where}.key: {spec.key!r} must be a lowercase slug")
        check(spec.key not in keys, f"{where}.key: {spec.key!r} is used twice")
        keys.add(spec.key)
        check(bool(spec.name.strip()), f"{where}.name: must not be empty")
        check("." in spec.media_player, f"{where}.media_player: {spec.media_player!r} is not an entity id")
        check(spec.method in METHODS, f"{where}.method: {spec.method!r} is not one of {METHODS}")
        check(
            bool(spec.methods) and all(m in RESOLVED_METHODS for m in spec.methods),
            f"{where}.methods: expected a non-empty list of {RESOLVED_METHODS}, got {spec.methods!r}",
        )
    check(sum(1 for t in targets if t.default) <= 1, "targets: more than one default TV")


def _is_hhmm(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        return False
    h, m = value[:2], value[3:]
    return h.isdigit() and m.isdigit() and 0 <= int(h) < 24 and 0 <= int(m) < 60


def to_dict(cfg: Config) -> dict[str, Any]:
    """Plain-dict view (paths as strings) for diagnostics. Holds no secrets."""

    def conv(obj: Any) -> Any:
        if is_dataclass(obj) and not isinstance(obj, type):
            return {f.name: conv(getattr(obj, f.name)) for f in fields(obj) if f.name != "path"}
        if isinstance(obj, Path):
            return str(obj)
        if isinstance(obj, list):
            return [conv(x) for x in obj]
        return obj

    return conv(cfg)
