<p align="center"><img src="https://raw.githubusercontent.com/kleinpimmel/jutsu-ha/main/custom_components/jutsu_tv/brand/icon@2x.png" alt="Jutsu TV" width="128"></p>

# Jutsu TV for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories)
[![Validate](https://github.com/kleinpimmel/jutsu-ha/actions/workflows/validate.yml/badge.svg)](https://github.com/kleinpimmel/jutsu-ha/actions/workflows/validate.yml)
[![Release](https://img.shields.io/github/v/release/kleinpimmel/jutsu-ha)](https://github.com/kleinpimmel/jutsu-ha/releases)

Watch [jut.su](https://jut.su) on your TV from Home Assistant: pick an anime in the sidebar, tap «Продолжить» or say
«смотри ван пис» in Telegram, and the episode starts on the TV in the TV's own player. Progress is written back to
jut.su exactly the way the site's player does it, so «На очереди», watched marks and resume points stay right on the
site too.

[Русская версия](README.ru.md)

![The Anime panel](docs/images/desktop-home.png)

## Features

- **Your own jut.su account.** Sign in with your login and password; Jutsu+ episodes play when the account has it.
- **Any TV Home Assistant knows.** LG webOS, Samsung, Sony Bravia and other DLNA renderers (direct UPnP, with seek and
  a TV-side playlist for gapless autoplay), Chromecast / Google TV, and any `media_player` that opens a URL (Kodi,
  Roku…). Add as many TVs as you have.
- **Progress on jut.su.** Positions are saved while you watch, an episode is marked watched at the end, the next one
  starts by itself (autoplay), openings and endings can be skipped with the site's own timecodes.
- **The Anime panel** in the sidebar: your queue, new episodes, recommendations, the catalog with filters, search,
  a details card with seasons and episodes, and a player bar with seek and a TV picker. Phone and desktop.
- **Telegram (optional).** Connect a chat through Home Assistant's Telegram bot and control everything in plain
  Russian: «смотри фрирен», «продолжи в спальне», «стоп», «что я смотрю», «каталог исекай 2024», «порекомендуй
  что-нибудь уютное» (English works too: "watch Frieren", "continue in the bedroom"). Lists come with buttons.
- **Notifications you choose.** New episodes of anime you follow, a morning digest, «next up», login problems, playback
  started / failed — to Telegram or any Home Assistant notify target (the mobile app), with quiet hours.
- **Ratings and artwork** from AniList, matched to jut.su titles; optional AI recommendations and title resolution
  through any Home Assistant conversation agent.
- **Standard Home Assistant entities and actions**: a media player (works with the media control card, the media
  browser and Assist), switches, a TV selector, sensors, and actions with response data for scripts.

## Requirements

- Home Assistant **2026.11** or newer.
- A jut.su account. Without Jutsu+ only the episodes the site shows for free will play; the integration says so
  instead of starting a black screen.
- A TV that Home Assistant already controls (LG webOS, Samsung, Sony Bravia, DLNA, Google Cast, Kodi, …), on the
  same network as Home Assistant. An Android TV / Google TV works through its **Google Cast** entity.

## Installation

### HACS / Marketplace

1. Open HACS (or **Settings → Marketplace** on Home Assistant 2026.11+), menu **⋮ → Custom repositories**.
2. Add `https://github.com/kleinpimmel/jutsu-ha` with the type **Integration**.
3. Find **Jutsu TV**, install it and restart Home Assistant.

### Manual

Copy `custom_components/jutsu_tv` from the [latest release](https://github.com/kleinpimmel/jutsu-ha/releases) into
`<config>/custom_components/` and restart Home Assistant.

## Setup

1. **Settings → Devices & services → Add integration → Jutsu TV.** Enter your jut.su login and password. They are
   checked with a real sign-in and stored in Home Assistant only (never logged, redacted in diagnostics).
2. **Add a TV.** First give the TV a fixed address in your router (a DHCP reservation) and make sure Home Assistant
   controls it (the table below says what to add). On the integration's page choose **Add TV**, pick the TV's media
   player, give it a name and the room names you use in commands («в гостиной, зал» / "living room"). The playback
   method is chosen automatically from the TV's integration. The first TV becomes the default. Until a TV exists,
   **Settings → System → Repairs** shows **Add a TV** and the panel says so. If the TV is not in the media player
   picker, Home Assistant does not control it yet: add its integration first.
3. **Open the panel.** «Anime» appears in the sidebar (path `/jutsu-tv`; the path and the title are options).
4. **Optional: notifications and Telegram.** **Add notification channel** on the integration's page. See
   [notifications and Telegram](docs/user/notifications.md).

### What to add in Home Assistant first, and the playback method per TV

| TV / player | Add this first in Home Assistant | Method on **Auto** | Seek | Gapless autoplay |
|---|---|---|---|---|
| LG webOS | **LG webOS TV**; accept the pairing prompt on the TV; to let Home Assistant turn it on, enable **LG Connect Apps** and **Mobile TV On** in the TV's network settings | the Jutsu app when the TV has it; else DLNA direct, the TV browser as a fallback | yes | yes (TV-side playlist; the app: its own) |
| Samsung Tizen | **Samsung Smart TV**; choose Allow on the TV | DLNA direct, then `play_media` | yes | yes |
| Sony Bravia | **Sony Bravia TV** (its own player only tunes channels and opens apps) | DLNA direct, then `play_media`; the TV has to answer as a DLNA renderer | yes | yes |
| Any other DLNA / UPnP renderer | **DLNA Digital Media Renderer** (usually discovered by itself) | DLNA direct | yes | when the renderer supports it |
| Chromecast, Google TV, Android TV | **Google Cast** (discovered by itself); add the Cast entity, not the Android TV Remote one | Cast with title, poster and buffered stream | yes | next episode starts fresh |
| Kodi, Roku, other players that open a link | their own integration | `media_player.play_media` with the URL | if the entity supports seek | next episode starts fresh |

The **Android TV Remote** and **Android Debug Bridge** integrations cannot open a video link (their `play_media`
only launches apps), and Sony Bravia's and Samsung's players only tune channels and open apps: for those TVs Auto
looks for a DLNA renderer, and an Android TV should be added through Google Cast. You can force a method per TV.
Video always reaches the TV through a small stream proxy inside Home Assistant
(`/api/jutsu_tv/<entry>/stream/<token>`, an unguessable token that lives only while the episode plays), because
jut.su's video links are short-lived, need a browser User-Agent, and many TVs cannot play https.

**LG specifics.** The TV's DLNA renderer must be reachable: give the TV a fixed address (DHCP reservation) and, if it
sleeps on Wi-Fi, prefer a cable, because a sleeping LG on Wi-Fi may not rejoin after a router restart. If the TV's
browser is on screen, Jutsu TV switches to the TV's own video player first. A home-screen app id can be set per TV for
the browser fallback.

**The Jutsu app on an LG.** With [Jutsu for webOS](https://github.com/kleinpimmel/jutsu-webos) 0.1.1 or newer installed on the TV,
episodes open in the app instead of streaming through Home Assistant (option **Play in the Jutsu app when the TV has
it**, on by default; it is checked at every start, so installing the app later just works). The app plays with the
account signed in on the TV, picks up where the site left off, saves the progress to jut.su itself and has its own
autoplay and opening / ending skipping. So Jutsu TV runs no tracker for such a start: the player bar shows **In the
Jutsu app on the TV**, `start` of the now-playing sensor reads `app` (`via: app`), the TV's remote controls playback,
and the library and queue are re-read from jut.su when the app leaves the screen. From app version 0.3.0 on, Jutsu TV
also reads what the app plays (every 10 s, on the home network): the media player and the now-playing sensor show the
episode, its title and position, a pause, and the next episode the app moved on to by itself; the media player has no
pause / stop / next buttons meanwhile, since the app is driven from the TV. The episode always resumes at the
site's saved position, and the quality is the app's own. Without the app, or when the TV refuses to launch it, the
start goes through DLNA as before.

**Chromecast specifics.** A cast entity reads `off` a few seconds after playback stops even with the TV still on. Pick a
**power entity** for the TV (for example the Android TV Remote `remote.*` entity) so autoplay knows the TV is still on.

## Options

**Settings → Devices & services → Jutsu TV → Configure.** The form has five sections; the names below are the labels
on the screen.

| Section | Option | Default | What it does |
|---|---|---|---|
| Playback | Quality | 1080p | The highest quality to open; falls back to the best lower one the episode has |
| Playback | Countdown before the next episode | 0 s | 0 starts the next episode at once; above 0, channels that get "next up" messages receive one with a Stop button first |
| Playback | Stream address | Home Assistant's internal URL | The address the TV uses to reach Home Assistant. Set it when the TV cannot reach that URL, or when Home Assistant only serves https, for example `http://192.0.2.10:8123` (plain http for LG TVs) |
| General and panel | Language | Home Assistant's language (ru / en) | Language of replies, notifications and the panel |
| General and panel | Show in the sidebar, Panel path, Sidebar title | on, `jutsu-tv`, Anime (Аниме in Russian) | The sidebar panel; a new path or title needs a page reload |
| Notifications | Quiet hours start / end | 00:00 / 08:00 | New-episode messages wait for the digest |
| Notifications | Check followed anime every | 30 min | How often followed anime are checked for new episodes |
| Library | Library sync time | 04:00 | Daily sync of the watched marks with jut.su |
| Recommendations and assistant | Assistant for titles and wishes | none | Optional conversation agent (LLM) for unclear titles and recommendation wishes |
| Recommendations and assistant | Recommendations, Daily recommendation request | on, «что посмотреть» | The «For you» row and the «порекомендуй …» command |

Autoplay, skip openings, skip endings and the default TV are entities (switches and a select), so you can change them
from dashboards and automations.

## Entities

Entity ids follow the device name, **Jutsu TV**; a second account gets `jutsu_tv_2_…`. The ids below are the English
ones; in another language Home Assistant derives them from the translated names.

| Entity | What it is |
|---|---|
| `media_player.jutsu_tv` | The player: what plays, position, artwork; play / pause / stop / next / previous / seek; source = TV; media browser and search |
| `sensor.jutsu_tv_now_playing` | `playing` / `paused` / `idle`, the episode and the start status (`starting`, `failed` with a reason) |
| `sensor.jutsu_tv_continue_watching`, `…_new_episodes`, `…_following`, `…_library`, `…_recent`, `…_recommendations` | Lists for dashboards and automations (attributes are not recorded) |
| `binary_sensor.jutsu_tv_sign_in` | Signed in to jut.su (on) or the session needs a new sign-in (off) |
| `switch.jutsu_tv_autoplay`, `switch.jutsu_tv_skip_openings`, `switch.jutsu_tv_skip_endings` | Playback settings |
| `select.jutsu_tv_default_tv` | The TV used when a command names none |
| `button.jutsu_tv_refresh_sign_in`, `button.jutsu_tv_sync_library` | Sign in to jut.su again now; sync watched marks now |

The panel's own sensors (`…_search_results`, `…_catalog_results`, `…_catalog_filters`, `…_selected_anime`) carry its data
and sit in the **Diagnostic** group of the device page.

## Actions

A `target` is a TV's name as shown on the integration page (for example `Living room`, case does not matter); its
internal key (`living_room`) works too. Left out, the TV in use is taken.

| Action | What it does |
|---|---|
| `jutsu_tv.play` | Play an anime (`anime`: title or slug, optional `season` and `episode`), an exact episode (`episode_id` or `episode_path`); `from_start` starts at 0:00 instead of the resume point (in the Jutsu app on an LG too, from app 0.3.1; an older app still plays it, from where the site left off, and the reply says so); optional `target`, `quality` |
| `jutsu_tv.continue` | Resume what you watched last, optional `target` |
| `jutsu_tv.command` | Run a text command («смотри наруто 5 в спальне», "watch Naruto 5 in the bedroom"); returns the reply |
| `jutsu_tv.switch_target` | Move the running episode to another TV at the same position |
| `jutsu_tv.search`, `jutsu_tv.get_anime`, `jutsu_tv.browse_catalog`, `jutsu_tv.recommend` | Search, an anime's seasons and episodes, the catalog, recommendations (response data) |
| `jutsu_tv.select_anime` | Open an anime's details card on the `selected_anime` sensor (the panel uses it) |
| `jutsu_tv.resolve` | Show how a title would be recognized (alias cache, fuzzy match, conversation agent, site search); nothing is played |
| `jutsu_tv.follow`, `jutsu_tv.unfollow` | New-episode notifications for an anime |
| `jutsu_tv.set_quality`, `jutsu_tv.sync_library`, `jutsu_tv.rematch_artwork` | Quality per anime, watched-marks sync, pick the artwork again |

Pause, resume, stop, next, previous and seek are the standard `media_player` actions on `media_player.jutsu_tv`.
Actions without `response_variable` return at once and the start shows up on `sensor.jutsu_tv_now_playing`; with
`response_variable` they wait for the result:

```yaml
action: jutsu_tv.play
data:
  anime: Frieren
  episode: 3
  target: Living room
response_variable: started
```

### Voice (Assist)

`media_player.jutsu_tv` supports Assist's built-in media intents ("pause", "next", "resume"). For free-form commands
add an automation with a **sentence trigger** (the `conversation` trigger): its `{text}` is a wildcard that takes the rest
of the sentence and hands it to `jutsu_tv.command`; the reply is spoken back:

```yaml
automation:
  - alias: Jutsu TV by voice
    triggers:
      - trigger: conversation
        command: "аниме {text}"      # "anime {text}" for English
    actions:
      - action: jutsu_tv.command
        data:
          text: "{{ trigger.slots.text }}"
          source: voice
        response_variable: result
      - set_conversation_response: "{{ result.reply }}"
```

Say «аниме смотри фрирен в спальне» and the command «смотри фрирен в спальне» runs. A sentence trigger matches the
words as the speech-to-text of your Assist pipeline writes them, so use the sentence in the language that pipeline
listens in. Sentences in triggers cannot contain punctuation. With `source: voice` the reply is also posted to a
connected Telegram chat when the command produces a list.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Nothing plays and the panel says "No TV yet" | Add a TV on the integration page (**Add TV**); Repairs shows **Add a TV** until you do. |
| The TV does not start, `failed` with `tv` | The TV is off or not reachable. Turn it on once; give it a fixed address. For LG, check that **LG webOS TV** in Home Assistant knows the TV's current address (reconfigure it after an address change). |
| The LG starts, then nothing plays | The TV cannot reach the stream URL: set **Stream base URL** to a plain http address of Home Assistant that the TV can open. |
| «Нужна подписка Jutsu+» | The episode is gated on jut.su for this account. |
| Sign-in fails / reauth keeps coming back | Home Assistant asks for the password in a notification on the integration (Settings > Devices & services); open it and enter the current one. Check the password on jut.su in a browser; if the site shows a captcha or a Cloudflare check, sign in there once from the same network and try again later. |
| Sony or Android TV: nothing plays | See the table under Setup: Sony needs to answer as a DLNA renderer, an Android TV is added through **Google Cast**. |
| Chromecast: autoplay stops after an episode | Set a power entity for that TV (see above). |
| Something else | **Download diagnostics** on the integration (secrets are redacted) and open an [issue](https://github.com/kleinpimmel/jutsu-ha/issues). Debug logs: `logger: logs: custom_components.jutsu_tv: debug`. |

## FAQ

**Does it bypass Jutsu+ or download videos?** No. It plays only what your own account can play on the site, while
you watch, with your own session.

**Where are my credentials?** In the integration's config entry in Home Assistant, like any other integration's
password. They are sent only to jut.su's login form.

**Does it work away from home?** The panel and controls do, wherever Home Assistant does. The TV fetches the
video from Home Assistant on your local network.

**Several accounts?** Add the integration once per jut.su account; each gets its own entities.

## Disclaimer

Unofficial project, not affiliated with jut.su. You are responsible for using it in line with the site's terms.
Artwork and ratings come from [AniList](https://anilist.co).

## License

[MIT](LICENSE)
