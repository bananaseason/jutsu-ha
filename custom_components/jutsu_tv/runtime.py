"""The runtime of one config entry: repository, site client, service, players, notifier and the background loops.

``build_runtime`` wires the components for an entry; ``Runtime`` owns their lifecycle. Everything that blocks (the HTTP
client's SSL context, the cookie file, the translation files, the database folder) runs in the executor.

Background loops (started by :meth:`Runtime.start` through the entry, so Home Assistant cancels them on unload):

* the heartbeat pushes the state every minute and renews the jut.su session before a command fails;
* the watcher loop re-reads the account's front page, the catalogue filters and the recommendations, backfills the
  titles, checks the followed anime for new episodes and runs the daily library sync and the ratings warm-up.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .artwork import ArtworkResolver
from .config import Config
from .const import CONF_DLNA_UDN, CONF_KEY, CONF_PASSWORD, CONF_USERNAME
from .core.alt_search import build_alt_search
from .core.credentials import Credentials
from .core.models import Anime, Episode
from .core.resolve import build_llm
from .core.service import Service
from .core.site import AuthFailed, JutsuSite, Site, SiteError
from .db.repo import Repo
from .entry_config import channel_subentries, target_subentries
from .ha.bridge import HassBridge
from .hub import HubNotifier, StateHub
from .i18n import FALLBACK, load, set_locale
from .jutsu import site as jutsu_site
from .jutsu.client import JutsuClient
from .log import event, get_logger
from .notify.channels import ChannelSender, channels_from_subentries
from .playback.base import Target
from .playback.discovery import async_location_for_udn, async_renderer_for_entity, dlna_device_factory
from .playback.proxy import StreamProxy, StreamRegistry
from .playback.target import build_targets

HEARTBEAT_S = 60
LOGIN_POLL_S = 30
PLAYER_STOP_TIMEOUT_S = 5.0

WatcherFn = Callable[[], Awaitable[Any]]
Spawn = Callable[[Coroutine[Any, Any, Any], str], "asyncio.Task[Any]"]


def create_client(profile_dir: Path, *, user_agent: str, min_interval_s: float) -> JutsuClient:
    """A jut.su client over the cookie file of ``profile_dir`` (blocking: run it in the executor)."""
    return JutsuClient(profile_dir, user_agent=user_agent, min_interval_s=min_interval_s)


# --- credentials and change detection -------------------------------------------------------------------------------


class EntryCredentialStore:
    """The account's login and password, kept in the config entry's data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        #: called with the new entry data right before it is written (the runtime then ignores that update)
        self.on_change: Callable[[Mapping[str, Any]], None] | None = None

    async def load(self) -> Credentials | None:
        login = self._entry.data.get(CONF_USERNAME)
        password = self._entry.data.get(CONF_PASSWORD)
        return Credentials(str(login), str(password)) if login and password else None

    async def save(self, creds: Credentials) -> None:
        self._write({**self._entry.data, CONF_USERNAME: creds.login, CONF_PASSWORD: creds.password})

    async def clear(self) -> None:
        self._write({k: v for k, v in self._entry.data.items() if k != CONF_PASSWORD})

    def _write(self, data: dict[str, Any]) -> None:
        if data == dict(self._entry.data):
            return
        if self.on_change is not None:
            self.on_change(data)
        self._hass.config_entries.async_update_entry(self._entry, data=data)


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def signature(
    entry: ConfigEntry,
    data: Mapping[str, Any] | None = None,
    targets: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[str, str]:
    """What the runtime was built from: ``(account, options and TVs)`` and the notification channels.

    A change of the channels alone is applied to the running notifier; any other change needs a new runtime.
    ``data`` / ``targets`` ({subentry id: data}) stand in for the entry's data and the data of some TVs: the
    signature the entry will have once the runtime itself has changed them."""
    core = [
        dict(entry.data if data is None else data),
        dict(entry.options),
        [(s.subentry_id, dict((targets or {}).get(s.subentry_id, s.data))) for s in target_subentries(entry)],
    ]
    channels = [(s.subentry_id, s.title, dict(s.data)) for s in channel_subentries(entry)]
    return _dump(core), _dump(channels)


# --- the service with a hook for "playback is over" ------------------------------------------------------------------


class HassService(Service):
    """The service, telling the runtime when a transition left nothing playing (a reload may be waiting)."""

    on_idle: Callable[[], None] | None = None

    async def on_transition(self, session: Any, name: str) -> None:
        await super().on_transition(session, name)
        if self.on_idle is not None and not self.tracker.is_active():
            self.on_idle()


# --- background loops -----------------------------------------------------------------------------------------------


class Loops:
    """The periodic work of a runtime. Each pass survives the errors of its steps."""

    def __init__(
        self,
        cfg: Config,
        service: Service,
        watcher: WatcherFn | None = None,
        *,
        library_sync: bool = True,
    ) -> None:
        self.cfg = cfg
        self.service = service
        self.watcher = watcher
        self.library_sync = library_sync

    async def heartbeat(self) -> None:
        log = get_logger("heartbeat")
        elapsed = 0.0
        while True:
            await asyncio.sleep(LOGIN_POLL_S)
            elapsed += LOGIN_POLL_S
            try:
                if self.service.login_required or self.service.needs_login_check():
                    await self.service.check_login()
                if elapsed >= HEARTBEAT_S:
                    elapsed = 0
                    await self.service.push_state()
            except Exception as err:  # noqa: BLE001 - the loop must go on
                event(log, "heartbeat.error", level=logging.WARNING, error=repr(err))

    async def _step(self, log: logging.Logger, name: str, step: Callable[[], Awaitable[Any]]) -> None:
        try:
            await step()
        except Exception as err:  # noqa: BLE001 - one failing step must not stop the others
            event(log, f"{name}_error", level=logging.WARNING, error=repr(err))

    async def _refresh_home(self) -> None:
        """The account's front page («На очереди» and the rest) is re-read every 30 minutes."""
        if self.service.home_due():
            await self.service.refresh_home()

    async def _refresh_catalog_filters(self) -> None:
        """The catalogue's genres, years and orders are read once a day."""
        if self.service.catalog_filters_due():
            await self.service.catalog_filters()

    async def _refresh_recommendations(self) -> None:
        """The recommendations row is rebuilt once a day."""
        if await self.service.recommend_due():
            await self.service.refresh_recommendations()

    async def _backfill_titles(self) -> None:
        """The AniList titles of every matched anime are fetched once, in batches; a pass with nothing left to fetch
        costs one SQL query."""
        art = self.service.artwork
        if art is not None and "anilist" in art.order:
            await art.backfill_titles()

    async def _refresh_all(self, log: logging.Logger) -> None:
        await self._step(log, "home.refresh", self._refresh_home)
        await self._step(log, "catalog.filters", self._refresh_catalog_filters)
        await self._step(log, "recommend.refresh", self._refresh_recommendations)
        await self._step(log, "titles", self._backfill_titles)

    async def _check_followed(self) -> None:
        if self.watcher is not None:
            await self.watcher()
            await self.service.push_state()

    async def _sync_library(self, log: logging.Logger) -> None:
        if self.library_sync and await self.service.library_sync_due():
            reply = await self.service.sync_library()
            event(log, "library.sync", ok=reply.ok, text=reply.text)

    async def _warm_ratings(self) -> None:
        if await self.service.ratings_due():  # nightly, after the sync has refreshed the anime pages
            await self.service.warm_ratings()

    async def watch(self) -> None:
        log = get_logger("watcher")
        interval = self.cfg.notify.check_interval_min * 60
        await self._refresh_all(log)  # the lists are there from the first minute
        while True:
            await asyncio.sleep(interval)
            await self._refresh_all(log)
            await self._step(log, "watcher", self._check_followed)
            await self._step(log, "library.sync", partial(self._sync_library, log))
            await self._step(log, "ratings", self._warm_ratings)


# --- the runtime ---------------------------------------------------------------------------------------------------


@dataclass
class Runtime:
    """Everything one config entry runs. ``entry.runtime_data`` is an instance of this class."""

    cfg: Config
    repo: Repo
    site: Site
    service: Service
    proxy: StreamProxy
    hub: StateHub
    notifier: HubNotifier
    sender: ChannelSender
    targets: dict[str, Target]
    loops: Loops
    client: JutsuClient | None = None
    reload_pending: bool = False
    applied: tuple[str, str] = ("", "")
    spawn: Spawn | None = None
    on_reload: Callable[[], None] | None = None
    tasks: list[asyncio.Task[Any]] = field(default_factory=list)
    log: logging.Logger = field(default_factory=lambda: get_logger("runtime"))

    async def start(self) -> None:
        """Start the service (it pushes its first state to the hub) and the background loops."""
        await self.service.start()
        for coro, name in (
            (self.loops.heartbeat(), "jutsu_tv heartbeat"),
            (self.loops.watch(), "jutsu_tv watcher"),
        ):
            self.tasks.append(self.spawn(coro, name) if self.spawn else asyncio.create_task(coro, name=name))

    async def stop(self) -> None:
        """Save the position, stop the renderer that is playing, then close everything."""
        for task in self.tasks:
            task.cancel()
        for task in self.tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self.tasks.clear()
        tracker = self.service.tracker
        player = tracker.player if tracker.is_active() else None
        await self.service.shutdown()  # saves the position first
        if player is not None:
            try:
                await asyncio.wait_for(player.stop(), PLAYER_STOP_TIMEOUT_S)
            except Exception as err:  # noqa: BLE001 - a TV that does not answer must not block the unload
                event(self.log, "unload.player_stop_failed", level=logging.WARNING, error=repr(err))
        await self.repo.close()
        if self.client is not None:
            await self.client.aclose()

    def note_data(self, data: Mapping[str, Any], entry: ConfigEntry) -> None:
        """The runtime itself is about to change the entry's data: do not treat it as a user change."""
        self.applied = signature(entry, data)

    @callback
    def reload_when_idle(self) -> None:
        """Run the reload a change asked for while an episode was playing."""
        if self.reload_pending and not self.service.tracker.is_active() and self.on_reload is not None:
            self.reload_pending = False
            event(self.log, "reload.run")
            self.on_reload()


# --- wiring ---------------------------------------------------------------------------------------------------------


def _load_locales(language: str) -> None:
    set_locale(language)
    load(FALLBACK)


def _build_watcher(cfg: Config, site: Site, repo: Repo, notifier: HubNotifier) -> WatcherFn:
    """One watcher pass: check the followed anime (one anime-page request each), queue or send, flush the digest.

    The newest episode is taken from the refreshed local catalogue so it carries the local ``Episode.id`` the
    notification and follow tables reference; quiet hours are evaluated in the host's local time."""
    from .notify.quiet_hours import QuietHours
    from .notify.watcher import check_new_episodes, send_digest

    quiet = QuietHours.parse(cfg.notify.quiet_hours)
    lang = cfg.service.locale

    async def newest_episode(_client: Any, slug: str) -> Episode:
        anime = await site.anime(slug)
        await repo.upsert_anime(anime)
        episodes = anime.episodes()
        if not episodes:
            raise LookupError(f"{slug}: no episodes listed")
        return episodes[-1]

    async def run() -> Any:
        now = datetime.now().astimezone()
        found = await check_new_episodes(
            None, repo, notifier, now=now, quiet_hours=quiet, newest_episode=newest_episode, lang=lang
        )
        if quiet is None or not quiet.contains(now):
            await send_digest(repo, notifier, now=now, lang=lang)
        return found

    return run


def _poster_resolver(repo: Repo) -> Callable[[str], Awaitable[str | None]]:
    """Resolve a poster for a slug the proxy has not seen (after a restart) from the stored anime. The image routes
    are public, so a slug the database does not know is not looked up on the site."""

    async def resolve(slug: str) -> str | None:
        anime = await repo.get_anime(slug, with_episodes=False)
        if anime is None:
            return None
        return getattr(anime, "poster_url", None) or jutsu_site.poster_url(slug)

    return resolve


def _build_artwork(cfg: Config, repo: Repo, site: Site, llm: Any = None) -> ArtworkResolver:
    """AniList / Kitsu artwork with the SQLite cache. ``llm`` is the title resolver's: the last strategy of the AniList
    match asks it to pick among the candidates; ``enrich`` reads the anime page once for a title whose original name
    is unknown."""

    async def lookup(slug: str) -> Anime | None:
        anime = await repo.get_anime(slug, with_episodes=False)
        return anime if anime is not None else await site.anime(slug)

    async def enrich(slug: str) -> Anime | None:
        await repo.upsert_anime(
            await site.anime(slug)
        )  # titles, years, the facts block (like the library sync)
        return await repo.get_anime(slug, with_episodes=False)

    async def stored(slug: str) -> Anime | None:
        return await repo.get_anime(slug, with_episodes=False)

    return ArtworkResolver(
        repo,
        provider_order=cfg.artwork.provider_order,
        cache_days=cfg.artwork.cache_days,
        lookup=lookup,
        stored=stored,
        enrich=enrich,
        llm=llm,
        llm_per_run=cfg.artwork.llm_per_run,
        llm_timeout_s=max(cfg.resolver.timeout_s, 20.0),
    )


async def build_runtime(hass: HomeAssistant, entry: ConfigEntry, cfg: Config) -> Runtime:
    """Open the database, create the site client and wire the service of ``entry`` (nothing is started yet)."""
    await hass.async_add_executor_job(_load_locales, cfg.service.locale)
    repo = await Repo.open(cfg.service.db_file)
    client: JutsuClient | None = None
    try:
        client = await hass.async_add_executor_job(
            partial(
                create_client,
                cfg.jutsu.profile_dir,
                user_agent=cfg.jutsu.user_agent,
                min_interval_s=cfg.jutsu.min_interval_s,
            )
        )
        return _assemble(hass, entry, cfg, repo, client)
    except BaseException:
        await repo.close()
        if client is not None:
            await client.aclose()
        raise


@callback
def _remember_udn(
    hass: HomeAssistant, entry: ConfigEntry, runtime_ref: list[Runtime], key: str, udn: str
) -> None:
    """Store the UPnP device name a DLNA target learnt into its subentry, so the next start (and a restart) finds the
    renderer by name. The running runtime already holds the name, so the change must not reload the entry (and stop
    the episode that is starting): the signature it was built from is moved along with the stored data."""
    for subentry in target_subentries(entry):
        data = subentry.data
        if str(data.get(CONF_KEY) or subentry.unique_id or subentry.subentry_id) != key:
            continue
        if data.get(CONF_DLNA_UDN):
            return
        new_data = {**data, CONF_DLNA_UDN: udn}
        if runtime_ref and runtime_ref[0].applied[0] == signature(entry)[0]:
            # before the update: its listeners start at once and compare against what the runtime was built from
            applied = runtime_ref[0].applied
            runtime_ref[0].applied = (
                signature(entry, targets={subentry.subentry_id: new_data})[0],
                applied[1],
            )
        hass.config_entries.async_update_subentry(entry, subentry, data=new_data)
        event(get_logger("runtime"), "dlna.udn_stored", entry=entry.entry_id, target=key)
        return


def _assemble(
    hass: HomeAssistant, entry: ConfigEntry, cfg: Config, repo: Repo, client: JutsuClient
) -> Runtime:
    site = JutsuSite(client, referer=jutsu_site.BASE_URL, user_agent=cfg.jutsu.user_agent)
    bridge = HassBridge(hass)
    runtime_ref: list[Runtime] = []  # filled once the runtime exists; the targets learn names only at a start
    targets = build_targets(
        cfg.targets,
        bridge,
        device_factory=dlna_device_factory(hass),
        locate=lambda udn: async_location_for_udn(hass, udn),
        discover=lambda entity_id: async_renderer_for_entity(hass, entity_id),
        learned=lambda key, udn: _remember_udn(hass, entry, runtime_ref, key, udn),
        timeout_s=cfg.playback.prepare_timeout_s,
    )
    hub = StateHub(hass, entry.entry_id)
    sender = ChannelSender(hass, channels_from_subentries(channel_subentries(entry)))
    notifier = HubNotifier(hub, sender)
    title_llm = build_llm(replace(cfg.resolver, timeout_s=max(cfg.resolver.timeout_s, 20.0)), bridge)
    artwork = _build_artwork(cfg, repo, site, title_llm)
    proxy = StreamProxy(
        StreamRegistry(),
        poster_headers=site.stream_headers(),
        poster_fallback=_poster_resolver(repo),
        artwork_resolver=partial(artwork.resolve_slug, stored_only=True),
    )
    store = EntryCredentialStore(hass, entry)
    service = HassService(
        cfg,
        repo,
        client,
        targets,
        notifier,
        site=site,
        proxy=proxy,
        credentials=store,
        artwork=artwork,
        llm=build_llm(cfg.resolver, bridge),
    )
    service.alt_search = build_alt_search(repo, artwork.providers, site.search)
    if cfg.recommend.enabled:
        llm = build_llm(replace(cfg.resolver, timeout_s=cfg.recommend.llm_timeout_s), bridge)
        service.enable_recommendations(artwork.providers, llm)
    loops = Loops(cfg, service, _build_watcher(cfg, site, repo, notifier))

    def spawn(coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task[Any]:
        return entry.async_create_background_task(hass, coro, name)

    runtime = Runtime(
        cfg,
        repo,
        site,
        service,
        proxy,
        hub,
        notifier,
        sender,
        targets,
        loops,
        client=client,
        applied=signature(entry),
        spawn=spawn,
    )
    runtime_ref.append(runtime)
    store.on_change = lambda data: runtime.note_data(data, entry)
    service.on_idle = runtime.reload_when_idle
    event(get_logger("runtime"), "wiring", entry=entry.entry_id, targets=",".join(targets) or "-")
    return runtime


async def async_verify_login(site: Site, username: str, password: str) -> None:
    """Check the jut.su session at setup; sign in with the stored credentials when it is anonymous.

    Raises :class:`~.jutsu.client.AuthFailed` when the site rejects the credentials and
    :class:`~.jutsu.client.SiteError` when it cannot be reached."""
    if await site.check_login():
        return
    await site.login(username, password)


__all__ = [
    "AuthFailed",
    "EntryCredentialStore",
    "HassService",
    "Loops",
    "Runtime",
    "SiteError",
    "async_verify_login",
    "build_runtime",
    "create_client",
    "signature",
]
