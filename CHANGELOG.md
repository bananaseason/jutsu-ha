# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow [Semantic Versioning](https://semver.org/).

## [0.3.4] - 2026-11-30

### Added
- A quiet author credit (github.com/kleinpimmel) at the bottom of every panel page; the README shows the icon.

### Changed
- New orange brand icon.

## [0.3.3] - 2026-11-30

### Changed
- New brand icon.

## [0.3.2] - 2026-11-30

### Changed
- The project moved to `github.com/kleinpimmel`; the Jutsu webOS app it launches is now `com.github.kleinpimmel.jutsu`
  (install the app's matching release on the TV).

## [0.3.1] - 2026-11-30

### Changed
- `from_start` on an LG whose Jutsu app is older than 0.3.1 now plays in the app as well, from where the site left off
  (a TV with the app never streams); the reply says it cannot start from the beginning, and `start.from_start` of the
  now-playing sensor (and the reply's `from_start`) reads `not_supported` (`yes` when the app starts at 0:00).

## [0.3.0] - 2026-11-30

### Added
- With [Jutsu for webOS](https://github.com/kleinpimmel/jutsu-webos) 0.3.0 or newer, Jutsu TV reads what the app
  plays: the media player and the now-playing sensor show the episode, its title and position, a pause and the next
  episode the app moved on to by itself. Meanwhile the media player has no pause / stop / next buttons and the panel's
  player bar shows the progress without them: the app is driven from the TV.
- `jutsu_tv.play` takes `from_start` with an anime (and season / episode) or an episode path too, not only with an
  episode id. In the Jutsu app on an LG it starts the episode at 0:00 from app 0.3.1 on.

### Changed
- The media player follows Home Assistant's TV-show fields: `media_title` is the episode (its title, else its label),
  `media_series_title` the anime, plus `media_season` and `media_episode`. Before, the anime was the title and the
  episode label the series title.

## [0.2.1] - 2026-11-30

### Fixed
- A title said to a voice assistant is found as speech-to-text spelled it: the matcher also compares how titles
  sound (unstressed vowels merged; such a match only adds a candidate for the conversation agent, never an automatic
  pick) and, when the whole query finds nothing, runs of its words («Харими Наджуцу» → «Хоримия»). The agent's prompt
  says a said title may be misheard.

## [0.2.0] - 2026-11-30

### Added
- LG webOS TVs with the [Jutsu for webOS](https://github.com/kleinpimmel/jutsu-webos) app (0.1.1 or newer) play episodes in the app
  (option **Play in the Jutsu app when the TV has it**, on by default). The app keeps the progress on jut.su itself;
  the now-playing sensor's `start` reads `app` (`via: app`), the panel's player bar says the episode is in the TV app,
  and the library and queue are re-read from jut.su when the app leaves the screen. Without the app, DLNA as before.

## [0.1.0] - 2026-11-30

First public release.

### Added
- Config flow with your own jut.su login, reauthentication and reconfiguration; options for language, quality, the
  panel, autoplay countdown, stream base URL, quiet hours, library sync and an optional conversation agent.
- TVs as config subentries: DLNA / UPnP direct (LG webOS, Samsung, Sony Bravia and other renderers), Google Cast, and
  any media player that opens a URL, with automatic method selection and a stream proxy inside Home Assistant.
- Progress written to jut.su like the site's player, autoplay of the next episode (TV-side playlist on DLNA), skipping
  openings and endings with the site's timecodes.
- The «Anime» sidebar panel: queue, new episodes, recommendations, catalogue, search, details card, player bar.
- Notification channels as config subentries: Telegram (with chat commands and buttons) and Home Assistant notify
  targets, each with its own choice of notifications; quiet hours and a daily digest.
- Entities: media player with browse and search, sensors, switches, a TV selector, buttons; actions with response
  data; diagnostics with secrets redacted; English and Russian translations.
- A Repairs issue «Add a TV» (and the same hint on the panel's Home tab) until the account has a TV; a hint on Home
  when the jut.su session is signed out.
- The `target` field of the actions takes a TV's name as shown in the integration (case-insensitive) as well as its key.
- Sentence-trigger recipe for Assist, a complete Russian README (`README.ru.md`), per-brand "add this first" table.
- Entity names read as labels: the sign-in binary sensor (no device class, states "Signed in" / "Signed out") and the
  button "Refresh sign-in"; the panel's data sensors are in the Diagnostic group.
- Russian texts address the user formally («вы») in the Home Assistant UI, the panel and the docs; one term each for
  autoplay (Автовоспроизведение), catalog (Каталог) and the DLNA device. The Telegram bot keeps its informal tone.
- Every form field has an explanation; the sidebar title defaults to «Аниме» in Russian.
