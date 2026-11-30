/*
 * Jutsu TV: the anime panel of Home Assistant.
 *
 * A `panel_custom` web component (`<jutsu-tv-panel>`) registered by the integration: a header with the title, the
 * search field and the tabs Home · Catalog · Settings, full-width poster rows, a details sheet on tap, and a player
 * bar pinned to the bottom on every tab. It only uses the `hass` object Home Assistant hands every panel and the
 * panel config the integration passes (`entry_id`, `lang`, `version`, `entities`, `targets`, `default_target`):
 * entity states are read from `hass.states` through `config.entities` (the panel re-renders when HA sets a new
 * `hass`), every action is `hass.callService` on the integration's `jutsu_tv.*` services or on the standard
 * media_player / switch / select / button services of its entities, and navigation is `history.pushState` +
 * `location-changed`. Vanilla JS, no build step, no imports.
 */

const PANEL_VERSION = "2026.11.03";
const TAG = "jutsu-tv-panel";
const ACCOUNT_URL = "/config/integrations/integration/jutsu_tv";

const QUALITIES = [1080, 720, 480, 360];
const SEEK = 2; // MediaPlayerEntityFeature.SEEK
const LONG_PRESS_MS = 520;
const START_PENDING_MS = 30000; // a press here counts as a start until the service says something, at most this long
const START_FAILED_MS = 120000; // how long the player bar shows a start that failed
const SEARCH_DEBOUNCE_MS = 600;
const WISH_DEBOUNCE_MS = 1200;
const WIDE_MIN = 860; // px of the panel: rows become wrapping grids, the player bar gets three columns
const TILE_MIN = 148; // grid tile width on wide screens
const ROWS_COLLAPSED = 2; // wide screens: a row shows two lines of tiles until «Показать все»

const STRINGS = {
  ru: {
    title: "Аниме",
    tab_home: "Главная",
    tab_catalog: "Каталог",
    tab_settings: "Настройки",
    search: "Поиск аниме",
    clear: "Очистить",
    menu: "Меню",
    row_found: "Найдено",
    row_queue: "На очереди",
    row_new: "Новые серии",
    row_foryou: "Для вас",
    row_recs: "Рекомендации",
    row_recent: "Недавнее",
    row_following: "Отслеживаемые",
    row_library: "В библиотеке",
    wish: "Что хочется? Например: уютная комедия",
    picking: "Подбираю…",
    searching: "Ищу…",
    nothing_found: "Ничего не нашлось",
    show_all: "Показать все",
    show_less: "Свернуть",
    empty_home: "Здесь появятся аниме, которые вы смотрите. Найдите что-нибудь через поиск или загляните в «Каталог».",
    no_tv: "Телевизор ещё не добавлен. Добавьте его в настройках интеграции",
    no_service: "Нет данных от Jutsu TV ({e}). Откройте Настройки > Устройства и службы и проверьте Jutsu TV.",
    watched_of: "Просмотрено {w} из {n}",
    watched_all: "Просмотрено",
    now_ep: "сейчас: {e}",
    nothing_playing: "Ничего не играет",
    idle_hint: "Нажатие — описание, удержание — смотреть",
    tile_hint: "Нажмите — описание, удерживайте — смотреть",
    continue: "Продолжить",
    watch: "Смотреть",
    from_start: "С начала",
    episodes: "Серии",
    follow: "Следить",
    unfollow: "Не следить",
    close: "Закрыть",
    more: "Ещё",
    less: "Свернуть",
    loading_card: "Загружаю карточку…",
    films: "фильм",
    prev: "Предыдущая серия",
    next: "Следующая серия",
    play: "Играть",
    pause: "Пауза",
    stop: "Стоп",
    tv: "Телевизор",
    starting: "Запускаю «{t}»",
    starting_on: "Запускаю «{t}» · {tv}",
    start_wait: "Запускаю…",
    start_tv: "Включаю телевизор…",
    start_video: "Открываю видео…",
    in_app: "В приложении Jutsu на телевизоре",
    start_busy: "Уже запускаю «{t}», подождите",
    start_failed: "Не запустилось",
    start_noanswer: "Запуск не начался: Jutsu TV не отвечает",
    start_err_tv: "Телевизор не отозвался: Home Assistant не видит его включённым",
    start_err_player: "Телевизор не открыл видео",
    moving: "Переключаю на: {tv}",
    tv_default: "Телевизор по умолчанию: {tv}",
    seeking: "Перематываю на {t}",
    followed: "«{t}» добавлено в отслеживаемые",
    unfollowed: "«{t}» убрано из отслеживаемых",
    failed: "Не получилось: {e}",
    cat_genres: "Жанры",
    cat_types: "Темы",
    cat_years: "Год",
    cat_sorts: "Порядок",
    cat_reset: "Сбросить",
    cat_page: "стр. {n}",
    cat_prev: "Назад",
    cat_next: "Дальше",
    cat_error: "Каталог недоступен: jut.su не отвечает. Попробуйте позже.",
    cat_no_filters: "Фильтры каталога ещё не загружены.",
    cat_hint: "Выберите жанры, темы или годы — или просто листайте лучшее по рейтингу.",
    cat_best: "Лучшее по рейтингу",
    cat_titles: "{n} на странице",
    set_playback: "Воспроизведение",
    set_tv: "Телевизор",
    set_autoplay: "Автовоспроизведение",
    set_autoplay_desc: "Следующая серия включается сама",
    set_skip_opening: "Пропускать опенинги",
    set_skip_opening_desc: "Сразу к серии, если на jut.su есть таймкоды",
    set_skip_ending: "Пропускать эндинги",
    set_skip_ending_desc: "Серия засчитывается сразу, дальше — следующая или стоп",
    set_quality: "Качество",
    set_quality_now: "Сейчас: {q}",
    set_quality_max: "максимальное",
    set_account: "Аккаунт jut.su",
    set_session_ok: "Вход на jut.su выполнен",
    set_session_bad: "Нужен вход на jut.su",
    set_signin: "Исправить вход",
    set_library: "Библиотека",
    set_relogin: "Обновить вход",
    set_sync: "Синхронизировать библиотеку",
    set_sync_started: "Синхронизирую библиотеку…",
    set_relogin_started: "Обновляю вход…",
    status_ongoing: "Онгоинг",
    status_finished: "Завершён",
    set_panel: "Панель {v}",
    ep_one: "серия",
    ep_few: "серии",
    ep_many: "серий",
  },
  en: {
    title: "Anime",
    tab_home: "Home",
    tab_catalog: "Catalog",
    tab_settings: "Settings",
    search: "Search anime",
    clear: "Clear",
    menu: "Menu",
    row_found: "Found",
    row_queue: "Up next",
    row_new: "New episodes",
    row_foryou: "For you",
    row_recs: "Recommended",
    row_recent: "Recent",
    row_following: "Following",
    row_library: "In library",
    wish: "What are you in the mood for?",
    picking: "Picking…",
    searching: "Searching…",
    nothing_found: "Nothing found",
    show_all: "Show all",
    show_less: "Show less",
    empty_home: "The anime you watch show up here. Search for something or open the Catalog.",
    no_tv: "No TV yet. Add one in the integration settings",
    no_service: "No data from Jutsu TV ({e}). Open Settings > Devices & services and check Jutsu TV.",
    watched_of: "Watched {w} of {n}",
    watched_all: "Watched",
    now_ep: "now: {e}",
    nothing_playing: "Nothing playing",
    idle_hint: "Tap a poster for details, hold to play",
    tile_hint: "Click for details, hold to play",
    continue: "Continue",
    watch: "Watch",
    from_start: "From the start",
    episodes: "Episodes",
    follow: "Follow",
    unfollow: "Unfollow",
    close: "Close",
    more: "More",
    less: "Less",
    loading_card: "Loading the card…",
    films: "film",
    prev: "Previous episode",
    next: "Next episode",
    play: "Play",
    pause: "Pause",
    stop: "Stop",
    tv: "TV",
    starting: "Starting «{t}»",
    starting_on: "Starting «{t}» · {tv}",
    start_wait: "Starting…",
    start_tv: "Waking the TV…",
    start_video: "Opening the video…",
    in_app: "In the Jutsu app on the TV",
    start_busy: "Already starting «{t}», hold on",
    start_failed: "Did not start",
    start_noanswer: "Nothing started: Jutsu TV did not answer",
    start_err_tv: "The TV did not answer: Home Assistant does not see it on",
    start_err_player: "The TV did not open the video",
    moving: "Moving to: {tv}",
    tv_default: "Default TV: {tv}",
    seeking: "Seeking to {t}",
    followed: "Following «{t}»",
    unfollowed: "Not following «{t}» any more",
    failed: "Failed: {e}",
    cat_genres: "Genres",
    cat_types: "Themes",
    cat_years: "Year",
    cat_sorts: "Order",
    cat_reset: "Reset",
    cat_page: "page {n}",
    cat_prev: "Back",
    cat_next: "Next",
    cat_error: "The catalog is unavailable: jut.su does not answer.",
    cat_no_filters: "The catalog filters are not loaded yet.",
    cat_hint: "Pick genres, themes or years, or browse the top rated.",
    cat_best: "Top rated",
    cat_titles: "{n} on this page",
    set_playback: "Playback",
    set_tv: "TV",
    set_autoplay: "Autoplay",
    set_autoplay_desc: "The next episode starts by itself",
    set_skip_opening: "Skip openings",
    set_skip_opening_desc: "Straight to the episode when jut.su has the timecodes",
    set_skip_ending: "Skip endings",
    set_skip_ending_desc: "The episode counts as watched at once; then the next one or stop",
    set_quality: "Quality",
    set_quality_now: "Now: {q}",
    set_quality_max: "highest",
    set_account: "jut.su account",
    set_session_ok: "Signed in to jut.su",
    set_session_bad: "jut.su sign-in needed",
    set_signin: "Fix sign-in",
    set_library: "Library",
    set_relogin: "Refresh sign-in",
    set_sync: "Sync the library",
    set_sync_started: "Syncing the library…",
    set_relogin_started: "Refreshing sign-in…",
    status_ongoing: "Ongoing",
    status_finished: "Finished",
    set_panel: "Panel {v}",
    ep_one: "episode",
    ep_few: "episodes",
    ep_many: "episodes",
  },
};

// mdi icon paths (Material Design Icons, Apache 2.0)
const AUTHOR_URL = "https://github.com/kleinpimmel";
const ICONS = {
  github:
    "M12,2A10,10 0 0,0 2,12C2,16.42 4.87,20.17 8.84,21.5C9.34,21.58 9.5,21.27 9.5,21V19.31C6.73,19.91 6.14,17.97 6.14,17.97C5.68,16.81 5.03,16.5 5.03,16.5C4.12,15.88 5.1,15.9 5.1,15.9C6.1,15.97 6.63,16.93 6.63,16.93C7.5,18.45 8.97,18 9.54,17.76C9.63,17.11 9.89,16.67 10.17,16.42C7.95,16.17 5.62,15.31 5.62,11.5C5.62,10.39 6,9.5 6.65,8.79C6.55,8.54 6.2,7.5 6.75,6.15C6.75,6.15 7.59,5.88 9.5,7.17C10.29,6.95 11.15,6.84 12,6.84C12.85,6.84 13.71,6.95 14.5,7.17C16.41,5.88 17.25,6.15 17.25,6.15C17.8,7.5 17.45,8.54 17.35,8.79C18,9.5 18.38,10.39 18.38,11.5C18.38,15.32 16.04,16.16 13.81,16.41C14.17,16.72 14.5,17.33 14.5,18.26V21C14.5,21.27 14.66,21.59 15.17,21.5C19.14,20.16 22,16.42 22,12A10,10 0 0,0 12,2Z",
  play: "M8,5.14V19.14L19,12.14L8,5.14Z",
  pause: "M14,19H18V5H14M6,19H10V5H6V19Z",
  next: "M16,18H18V6H16M6,18L14.5,12L6,6V18Z",
  prev: "M6,18V6H8V18H6M9.5,12L18,6V18L9.5,12Z",
  stop: "M18,18H6V6H18V18Z",
  tv: "M21,17H3V5H21M21,3H3A2,2 0 0,0 1,5V17A2,2 0 0,0 3,19H8V21H16V19H21A2,2 0 0,0 23,17V5A2,2 0 0,0 21,3Z",
  search:
    "M9.5,3A6.5,6.5 0 0,1 16,9.5C16,11.11 15.41,12.59 14.44,13.73L14.71,14H15.5L20.5,19L19,20.5L14,15.5V14.71L13.73,14.44C12.59,15.41 11.11,16 9.5,16A6.5,6.5 0 0,1 3,9.5A6.5,6.5 0 0,1 9.5,3M9.5,5C7,5 5,7 5,9.5C5,12 7,14 9.5,14C12,14 14,12 14,9.5C14,7 12,5 9.5,5Z",
  close:
    "M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z",
  check: "M21,7L9,19L3.5,13.5L4.91,12.09L9,16.17L19.59,5.59L21,7Z",
  star: "M12,17.27L18.18,21L16.54,13.97L22,9.24L14.81,8.62L12,2L9.19,8.62L2,9.24L7.45,13.97L5.82,21L12,17.27Z",
  down: "M7.41,8.58L12,13.17L16.59,8.58L18,10L12,16L6,10L7.41,8.58Z",
  left: "M15.41,16.58L10.83,12L15.41,7.41L14,6L8,12L14,18L15.41,16.58Z",
  right: "M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z",
  restart:
    "M12,4C14.1,4 16.1,4.8 17.6,6.3C20.7,9.4 20.7,14.5 17.6,17.6C15.8,19.5 13.3,20.2 10.9,19.9L11.4,17.9C13.1,18.1 14.9,17.5 16.2,16.2C18.5,13.9 18.5,10.1 16.2,7.7C15.1,6.6 13.5,6 12,6V10.6L7,5.6L12,0.6V4M6.3,17.6C3.7,15 3.3,11 5.1,7.9L6.6,9.4C5.5,11.6 5.9,14.4 7.8,16.2C8.3,16.7 8.9,17.1 9.6,17.4L9,19.4C8,19 7.1,18.4 6.3,17.6Z",
  list: "M7,5H21V7H7V5M7,13V11H21V13H7M4,4.5A1.5,1.5 0 0,1 5.5,6A1.5,1.5 0 0,1 4,7.5A1.5,1.5 0 0,1 2.5,6A1.5,1.5 0 0,1 4,4.5M4,10.5A1.5,1.5 0 0,1 5.5,12A1.5,1.5 0 0,1 4,13.5A1.5,1.5 0 0,1 2.5,12A1.5,1.5 0 0,1 4,10.5M7,19V17H21V19H7M4,16.5A1.5,1.5 0 0,1 5.5,18A1.5,1.5 0 0,1 4,19.5A1.5,1.5 0 0,1 2.5,18A1.5,1.5 0 0,1 4,16.5Z",
  bell: "M10 21H14C14 22.1 13.1 23 12 23S10 22.1 10 21M21 19V20H3V19L5 17V11C5 7.9 7 5.2 10 4.3V4C10 2.9 10.9 2 12 2S14 2.9 14 4V4.3C17 5.2 19 7.9 19 11V17L21 19M17 11C17 8.2 14.8 6 12 6S7 8.2 7 11V18H17V11Z",
  bellOn:
    "M21,19V20H3V19L5,17V11C5,7.9 7.03,5.17 10,4.29C10,4.19 10,4.1 10,4A2,2 0 0,1 12,2A2,2 0 0,1 14,4C14,4.1 14,4.19 14,4.29C16.97,5.17 19,7.9 19,11V17L21,19M14,21A2,2 0 0,1 12,23A2,2 0 0,1 10,21M19.75,3.19L18.33,4.61C20.04,6.3 21,8.6 21,11H23C23,8.07 21.84,5.25 19.75,3.19M1,11H3C3,8.6 3.96,6.3 5.67,4.61L4.25,3.19C2.16,5.25 1,8.07 1,11Z",
  menu: "M3,6H21V8H3V6M3,11H21V13H3V11M3,16H21V18H3V16Z",
  ok: "M12 2C6.5 2 2 6.5 2 12S6.5 22 12 22 22 17.5 22 12 17.5 2 12 2M10 17L5 12L6.41 10.59L10 14.17L17.59 6.58L19 8L10 17Z",
  alert:
    "M13,13H11V7H13M13,17H11V15H13M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2Z",
  sync: "M12,18A6,6 0 0,1 6,12C6,11 6.25,10.03 6.7,9.2L5.24,7.74C4.46,8.97 4,10.43 4,12A8,8 0 0,0 12,20V23L16,19L12,15M12,4V1L8,5L12,9V6A6,6 0 0,1 18,12C18,13 17.75,13.97 17.3,14.8L18.76,16.26C19.54,15.03 20,13.57 20,12A8,8 0 0,0 12,4Z",
  login:
    "M11 7L9.6 8.4L12.2 11H2V13H12.2L9.6 15.6L11 17L16 12L11 7M20 19H12V21H20C21.1 21 22 20.1 22 19V5C22 3.9 21.1 3 20 3H12V5H20V19Z",
  account:
    "M12,19.2C9.5,19.2 7.29,17.92 6,16C6.03,14 10,12.9 12,12.9C14,12.9 17.97,14 18,16C16.71,17.92 14.5,19.2 12,19.2M12,5A3,3 0 0,1 15,8A3,3 0 0,1 12,11A3,3 0 0,1 9,8A3,3 0 0,1 12,5M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12C22,6.47 17.5,2 12,2Z",
  magic:
    "M7.5,5.6L5,7L6.4,4.5L5,2L7.5,3.4L10,2L8.6,4.5L10,7L7.5,5.6M19.5,15.4L22,14L20.6,16.5L22,19L19.5,17.6L17,19L18.4,16.5L17,14L19.5,15.4M22,2L20.6,4.5L22,7L19.5,5.6L17,7L18.4,4.5L17,2L19.5,3.4L22,2M13.34,12.78L15.78,10.34L13.66,8.22L11.22,10.66L13.34,12.78M14.37,7.29L16.71,9.63C17.1,10 17.1,10.65 16.71,11.04L5.04,22.71C4.65,23.1 4,23.1 3.63,22.71L1.29,20.37C0.9,20 0.9,19.35 1.29,18.96L12.96,7.29C13.35,6.9 14,6.9 14.37,7.29Z",
  home: "M10,20V14H14V20H19V12H22L12,3L2,12H5V20H10Z",
  grid: "M3 11H11V3H3M5 5H9V9H5M13 21H21V13H13M15 15H19V19H15M3 21H11V13H3M5 15H9V19H5M13 3V11H21V3M19 9H15V5H19Z",
  cog: "M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z",
};

const CSS = `
:host {
  display: block;
  height: 100vh; /* the panel is the whole viewport (HA draws no header for custom panels), whatever its parent says */
  height: 100dvh;
  /* The panel clears the notch and the home indicator itself (panel_custom handle_safe_area: true, else HA 2026.10+
     pads its container as well and the player bar ends below the screen). HA's resolved insets first: the companion
     app can set them where env() says 0, and the sidebar already covers its own side. */
  --jt-inset-top: var(--safe-area-inset-top, env(safe-area-inset-top, 0px));
  --jt-inset-bottom: var(--safe-area-inset-bottom, env(safe-area-inset-bottom, 0px));
  --jt-inset-left: var(--safe-area-content-inset-left, var(--safe-area-inset-left, env(safe-area-inset-left, 0px)));
  --jt-inset-right: var(--safe-area-content-inset-right, var(--safe-area-inset-right, env(safe-area-inset-right, 0px)));
  --jt-gutter: 16px;
  --jt-radius: 16px;
  --jt-text: var(--primary-text-color, #e8eaed);
  --jt-muted: var(--secondary-text-color, #9aa0a6);
  --jt-accent: var(--primary-color, #4f8cff);
  --jt-on-accent: var(--text-primary-color, #fff);
  --jt-card: var(--card-background-color, #1d1f24);
  --jt-surface: color-mix(in srgb, var(--jt-card) 62%, transparent);
  --jt-surface-strong: color-mix(in srgb, var(--jt-card) 84%, transparent);
  --jt-line: color-mix(in srgb, var(--jt-text) 11%, transparent);
  --jt-hover: color-mix(in srgb, var(--jt-text) 8%, transparent);
  --jt-chip: color-mix(in srgb, var(--jt-text) 9%, transparent);
  --jt-blur: blur(22px) saturate(150%);
  --jt-star: #ffc94d;
  --jt-ok: #4cd08d;
  --jt-bad: #ff6b6b;
  color: var(--jt-text);
  font-family: var(--paper-font-body1_-_font-family, var(--ha-font-family-body, Roboto, system-ui, -apple-system, "Segoe UI", sans-serif));
  -webkit-font-smoothing: antialiased;
}
* { box-sizing: border-box; }
button { font: inherit; color: inherit; }
svg.i { width: 24px; height: 24px; fill: currentColor; flex: none; display: block; }
[hidden] { display: none !important; }

.app {
  position: relative; height: 100%; display: flex; flex-direction: column; overflow: hidden;
  background: var(--lovelace-background, var(--primary-background-color, #0f1115));
  container-type: inline-size; container-name: app;
}
.app::before { /* the frosted glow behind everything */
  content: ""; position: absolute; inset: -20% -10% auto -10%; height: 70%; pointer-events: none; z-index: 0;
  background:
    radial-gradient(60% 60% at 15% 10%, color-mix(in srgb, var(--jt-accent) 26%, transparent), transparent 70%),
    radial-gradient(50% 50% at 90% 0%, color-mix(in srgb, #b26bff 18%, transparent), transparent 70%);
  filter: blur(10px);
}
.scroller {
  position: relative; z-index: 1; flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden;
  overscroll-behavior: contain; -webkit-overflow-scrolling: touch; scrollbar-width: thin;
}
.app.locked .scroller { overflow: hidden; }

/* ---------------------------------------------------------------- header */
header.top {
  position: sticky; top: 0; z-index: 5;
  padding: calc(8px + var(--jt-inset-top)) calc(var(--jt-gutter) + var(--jt-inset-right)) 0 calc(var(--jt-gutter) + var(--jt-inset-left));
  background: color-mix(in srgb, var(--primary-background-color, #0f1115) 55%, transparent);
  -webkit-backdrop-filter: var(--jt-blur); backdrop-filter: var(--jt-blur);
  border-bottom: 1px solid var(--jt-line);
  display: grid; grid-template-columns: auto auto 1fr auto; grid-template-areas: "menu title . searchbtn" "tabs tabs tabs tabs";
  align-items: center; column-gap: 8px;
}
header.top.searching { grid-template-areas: "menu search search search" "tabs tabs tabs tabs"; }
.menu-btn { grid-area: menu; margin-left: -8px; }
.app:not(.narrow) .menu-btn { display: none; }
.app:not(.narrow) header.top { grid-template-columns: 0 auto 1fr auto; }
.brand { grid-area: title; font-size: 22px; font-weight: 700; letter-spacing: .2px; display: flex; align-items: center; gap: 8px; min-height: 44px; }
.brand .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--jt-accent); box-shadow: 0 0 12px var(--jt-accent); }
header.top.searching .brand, header.top.searching .search-toggle { display: none; }
.search-toggle { grid-area: searchbtn; }
.search { grid-area: search; display: none; align-items: center; gap: 8px; height: 40px; padding: 0 6px 0 12px; border-radius: 12px;
  background: var(--jt-chip); border: 1px solid var(--jt-line); min-width: 0; }
header.top.searching .search { display: flex; }
.search:focus-within { border-color: color-mix(in srgb, var(--jt-accent) 70%, transparent); }
.search svg { width: 20px; height: 20px; color: var(--jt-muted); }
.search input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--jt-text); font: inherit; font-size: 16px; height: 100%; }
.search input::placeholder { color: var(--jt-muted); }
.search input::-webkit-search-cancel-button { display: none; }
nav.tabs { grid-area: tabs; display: flex; gap: 4px; margin: 2px -4px 0; overflow-x: auto; scrollbar-width: none; }
nav.tabs::-webkit-scrollbar { display: none; }
.tab { position: relative; border: 0; background: none; cursor: pointer; padding: 10px 12px 12px; font-size: 15px; font-weight: 600;
  color: var(--jt-muted); display: flex; gap: 8px; align-items: center; white-space: nowrap; border-radius: 10px 10px 0 0; }
.tab svg { width: 18px; height: 18px; }
.tab:hover { color: var(--jt-text); }
.tab[aria-selected="true"] { color: var(--jt-text); }
.tab[aria-selected="true"]::after { content: ""; position: absolute; left: 12px; right: 12px; bottom: 0; height: 3px; border-radius: 3px 3px 0 0; background: var(--jt-accent); }

.icon-btn { border: 0; background: none; cursor: pointer; width: 40px; height: 40px; border-radius: 50%; display: inline-flex;
  align-items: center; justify-content: center; color: var(--jt-text); flex: none; padding: 0; }
.icon-btn:hover { background: var(--jt-hover); }
.icon-btn:disabled { opacity: .35; cursor: default; background: none; }
.icon-btn.small { width: 32px; height: 32px; }
.icon-btn.small svg { width: 20px; height: 20px; }

@container app (min-width: ${WIDE_MIN}px) {
  header.top, header.top.searching { grid-template-columns: auto auto auto 1fr; grid-template-areas: "menu title tabs search"; column-gap: 20px; padding-bottom: 0; }
  .app:not(.narrow) header.top { grid-template-columns: 0 auto auto 1fr; }
  .brand { min-height: 60px; }
  header.top .brand { display: flex !important; }
  .search { display: flex; justify-self: end; width: min(420px, 100%); }
  .search-toggle { display: none !important; }
  .search:not(.has-text) .search-x { display: none; }
  nav.tabs { margin: 0; align-self: stretch; align-items: flex-end; }
  .tab { padding: 18px 14px 20px; }
}

/* ---------------------------------------------------------------- views */
main { position: relative; z-index: 1; padding: 8px 0 calc(24px + var(--jt-inset-bottom)); }
.credit { display: flex; justify-content: center; padding: 28px calc(var(--jt-gutter) + var(--jt-inset-right)) 4px calc(var(--jt-gutter) + var(--jt-inset-left)); }
.credit a { display: inline-flex; align-items: center; gap: 6px; color: var(--jt-muted); font-size: 12px; text-decoration: none; opacity: .75; }
.credit a:hover, .credit a:focus-visible { opacity: 1; text-decoration: underline; }
.credit svg { width: 14px; height: 14px; fill: currentColor; }
.view { display: none; }
.view.active { display: block; animation: fade .18s ease-out; }
@keyframes fade { from { opacity: .4; } to { opacity: 1; } }

section.row { margin: 18px 0 6px; scroll-margin-top: 120px; }
.row-head { display: flex; align-items: center; gap: 10px; padding: 0 calc(var(--jt-gutter) + var(--jt-inset-right)) 0 calc(var(--jt-gutter) + var(--jt-inset-left)); min-height: 36px; flex-wrap: wrap; }
.row-head h2 { margin: 0; font-size: 19px; font-weight: 700; display: flex; align-items: center; gap: 8px; }
.row-head h2 .count { font-size: 13px; font-weight: 600; color: var(--jt-muted); padding: 2px 8px; border-radius: 10px; background: var(--jt-chip); }
.row-head .spacer { flex: 1; }
.row-head .link { border: 0; background: none; color: var(--jt-accent); font-weight: 600; font-size: 14px; cursor: pointer; padding: 6px 8px; border-radius: 8px; }
.row-head .link:hover { background: var(--jt-hover); }
.row-head .collapse-btn { display: inline-flex; align-items: center; gap: 4px; }
.row-head .collapse-btn svg { width: 20px; height: 20px; transition: transform .2s; }
.row-head .collapse-btn.open svg { transform: rotate(180deg); }
.wish { flex-basis: 100%; display: flex; align-items: center; gap: 8px; height: 40px; padding: 0 12px; margin: 4px 0 2px; border-radius: 12px;
  background: var(--jt-chip); border: 1px solid var(--jt-line); }
.wish svg { width: 18px; height: 18px; color: var(--jt-accent); }
.wish input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--jt-text); font: inherit; font-size: 15px; }
.wish input::placeholder { color: var(--jt-muted); }
.wish .busy { font-size: 13px; color: var(--jt-muted); white-space: nowrap; }

.tiles {
  display: grid; grid-auto-flow: column; grid-auto-columns: 124px; gap: 12px; overflow-x: auto; overflow-y: hidden;
  padding: 10px calc(var(--jt-gutter) + var(--jt-inset-right)) 8px calc(var(--jt-gutter) + var(--jt-inset-left));
  scroll-snap-type: x proximity; scroll-padding: 0 var(--jt-gutter); scrollbar-width: none; overscroll-behavior-x: contain;
}
.tiles::-webkit-scrollbar { display: none; }
.tiles.grid, .tiles.grid-always { grid-auto-flow: row; grid-auto-columns: auto; grid-template-columns: repeat(auto-fill, minmax(100px, 1fr)); overflow: visible; gap: 14px 10px; }
@container app (min-width: ${WIDE_MIN}px) {
  .tiles { grid-auto-flow: row; grid-auto-columns: auto; grid-template-columns: repeat(auto-fill, minmax(${TILE_MIN}px, 1fr)); overflow: visible; gap: 18px 16px; }
  .tiles.grid, .tiles.grid-always { grid-template-columns: repeat(auto-fill, minmax(${TILE_MIN}px, 1fr)); }
  .tiles:not(.all) > .extra { display: none; }
  section.row { margin-top: 26px; }
  .wish { flex-basis: auto; width: min(560px, 100%); }
}
@container app (max-width: ${WIDE_MIN - 1}px) {
  .tiles .extra { display: block; }
}

.tile { position: relative; scroll-snap-align: start; min-width: 0; cursor: pointer; -webkit-user-select: none; user-select: none;
  -webkit-touch-callout: none; border: 0; background: none; padding: 0; text-align: left; color: inherit; }
.tile .poster { position: relative; aspect-ratio: 2 / 3; border-radius: 12px; overflow: hidden;
  background: linear-gradient(160deg, hsl(var(--h, 220) 45% 32%), hsl(calc(var(--h, 220) + 40) 50% 16%));
  box-shadow: 0 6px 18px rgba(0,0,0,.28); transition: transform .18s ease, box-shadow .18s ease; }
.tile .poster .initials { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; padding: 10px;
  font-size: 15px; font-weight: 700; text-align: center; color: rgba(255,255,255,.82); line-height: 1.2; }
.tile .poster img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; }
.tile .poster img.broken { display: none; }
.tile .poster::after { content: ""; position: absolute; inset: 55% 0 0 0; background: linear-gradient(transparent, rgba(0,0,0,.55)); pointer-events: none; }
.tile:hover .poster { transform: translateY(-2px); box-shadow: 0 10px 26px rgba(0,0,0,.38); }
.tile.pressing .poster { transform: scale(.96); }
.tile:focus-visible { outline: none; }
.tile:focus-visible .poster { outline: 2px solid var(--jt-accent); outline-offset: 2px; }
.badge { position: absolute; top: 6px; z-index: 2; display: inline-flex; align-items: center; gap: 2px; height: 22px; padding: 0 7px;
  border-radius: 11px; font-size: 12px; font-weight: 700; color: #fff; background: rgba(10,12,16,.62);
  -webkit-backdrop-filter: blur(8px); backdrop-filter: blur(8px); }
.badge svg { width: 13px; height: 13px; }
.badge.rating { left: 6px; }
.badge.rating svg { color: var(--jt-star); }
.badge.mark { right: 6px; width: 22px; padding: 0; justify-content: center; }
.badge.mark.done { background: color-mix(in srgb, var(--jt-ok) 85%, black); }
.badge.mark.fav { background: color-mix(in srgb, var(--jt-accent) 88%, black); }
.badge.new { left: 6px; top: auto; bottom: 10px; background: var(--jt-accent); }
.tile .bar { position: absolute; left: 0; right: 0; bottom: 0; height: 4px; z-index: 2; background: rgba(255,255,255,.22); }
.tile .bar i { display: block; height: 100%; background: var(--jt-accent); border-radius: 0 2px 2px 0; }
.tile .hover-play { position: absolute; right: 8px; bottom: 12px; z-index: 3; width: 42px; height: 42px; border-radius: 50%; border: 0;
  background: var(--jt-accent); color: var(--jt-on-accent); display: flex; align-items: center; justify-content: center; cursor: pointer;
  opacity: 0; transform: translateY(6px); transition: opacity .15s, transform .15s; box-shadow: 0 6px 16px rgba(0,0,0,.4); }
@media (hover: hover) { .tile:hover .hover-play { opacity: 1; transform: none; } }
.tile .t { margin: 8px 2px 0; font-size: 14px; font-weight: 600; line-height: 1.25; display: -webkit-box; -webkit-line-clamp: 2;
  -webkit-box-orient: vertical; overflow: hidden; }
.tile .s { margin: 3px 2px 0; font-size: 12.5px; color: var(--jt-muted); line-height: 1.3; display: -webkit-box; -webkit-line-clamp: 2;
  -webkit-box-orient: vertical; overflow: hidden; }
.tile.skeleton .poster { background: var(--jt-chip); box-shadow: none; }
.tile.skeleton .t, .tile.skeleton .s { height: 12px; border-radius: 6px; background: var(--jt-chip); }
.tile.skeleton .s { width: 60%; }
.shimmer { position: relative; overflow: hidden; }
.shimmer::after, .tile.skeleton .poster::after { content: ""; position: absolute; inset: 0;
  background: linear-gradient(100deg, transparent 20%, color-mix(in srgb, var(--jt-text) 8%, transparent) 50%, transparent 80%);
  animation: shimmer 1.3s infinite; }
@keyframes shimmer { from { transform: translateX(-100%); } to { transform: translateX(100%); } }

.note { margin: 14px calc(var(--jt-gutter) + var(--jt-inset-right)) 0 calc(var(--jt-gutter) + var(--jt-inset-left)); padding: 14px 16px;
  border-radius: var(--jt-radius); background: var(--jt-surface); border: 1px solid var(--jt-line); color: var(--jt-muted); font-size: 14px; line-height: 1.45;
  -webkit-backdrop-filter: var(--jt-blur); backdrop-filter: var(--jt-blur); display: flex; gap: 12px; align-items: center; }
.note.error { color: var(--jt-text); }
a.note { text-decoration: none; color: var(--jt-text); }
a.note span { text-decoration: underline; text-decoration-color: var(--jt-line); text-underline-offset: 3px; }
.note.error svg { color: var(--jt-bad); }
.note svg { color: var(--jt-accent); }
.inline-msg { padding: 8px var(--jt-gutter) 4px; color: var(--jt-muted); font-size: 14px; }

/* ---------------------------------------------------------------- catalog */
.filters { padding: 6px 0 2px; }
.frow { display: flex; align-items: center; gap: 8px; padding: 2px 0; }
.flabel { flex: none; font-size: 11.5px; font-weight: 700; letter-spacing: .5px; text-transform: uppercase; color: var(--jt-muted); }
.flabel.out { display: none; }
.flabel.in { align-self: center; padding-right: 2px; }
.chips { display: flex; align-items: center; gap: 8px; overflow-x: auto; scrollbar-width: none; min-width: 0; flex: 1;
  padding: 4px calc(var(--jt-gutter) + var(--jt-inset-right)) 4px calc(var(--jt-gutter) + var(--jt-inset-left)); }
.chips::-webkit-scrollbar { display: none; }
.chip { flex: none; display: inline-flex; align-items: center; gap: 6px; height: 34px; padding: 0 14px; border-radius: 17px; cursor: pointer;
  border: 1px solid var(--jt-line); background: var(--jt-chip); color: var(--jt-text); font-size: 14px; font-weight: 500; white-space: nowrap; }
.chip:hover { background: color-mix(in srgb, var(--jt-text) 14%, transparent); }
a.chip { text-decoration: none; }
.chip svg { width: 16px; height: 16px; }
.chip.on { background: var(--jt-accent); border-color: transparent; color: var(--jt-on-accent); }
.chip.pending { opacity: .7; }
.chip.ghost { background: transparent; }
@container app (min-width: ${WIDE_MIN}px) {
  .chips { flex-wrap: wrap; overflow: visible; padding-left: 0; }
  .frow { align-items: flex-start; }
  .flabel.in { display: none; }
  .flabel.out { display: block; width: 100px; padding: 14px 0 0 calc(var(--jt-gutter) + var(--jt-inset-left)); box-sizing: content-box; }
}
.cat-head { display: flex; align-items: center; gap: 10px; padding: 14px calc(var(--jt-gutter) + var(--jt-inset-right)) 0 calc(var(--jt-gutter) + var(--jt-inset-left)); flex-wrap: wrap; }
.cat-head h2 { margin: 0; font-size: 19px; }
.cat-head .sub { color: var(--jt-muted); font-size: 14px; }
.cat-head .spacer { flex: 1; }
.pager { display: flex; justify-content: center; align-items: center; gap: 10px; padding: 18px var(--jt-gutter) 8px; }
.pager .pg { min-width: 84px; justify-content: center; }
.pager .num { font-weight: 600; color: var(--jt-muted); min-width: 64px; text-align: center; }

/* ---------------------------------------------------------------- settings */
.cards { display: grid; gap: 16px; padding: 16px calc(var(--jt-gutter) + var(--jt-inset-right)) 0 calc(var(--jt-gutter) + var(--jt-inset-left)); grid-template-columns: 1fr; }
@container app (min-width: ${WIDE_MIN}px) { .cards { grid-template-columns: repeat(auto-fill, minmax(380px, 1fr)); align-items: start; } }
.card { border-radius: var(--jt-radius); background: var(--jt-surface); border: 1px solid var(--jt-line); padding: 16px;
  -webkit-backdrop-filter: var(--jt-blur); backdrop-filter: var(--jt-blur); box-shadow: 0 8px 30px rgba(0,0,0,.18); }
.card h3 { margin: 0 0 12px; font-size: 16px; display: flex; gap: 10px; align-items: center; }
.card h3 svg { color: var(--jt-accent); width: 22px; height: 22px; }
.line { display: flex; align-items: center; gap: 12px; padding: 10px 0; border-top: 1px solid var(--jt-line); min-height: 52px; }
.line:first-of-type { border-top: 0; }
.line .grow { flex: 1; min-width: 0; }
.line .k { font-weight: 600; font-size: 15px; }
.line .v { color: var(--jt-muted); font-size: 13px; margin-top: 2px; overflow-wrap: anywhere; }
.line svg.state { width: 22px; height: 22px; }
.line svg.state.ok { color: var(--jt-ok); }
.line svg.state.bad { color: var(--jt-bad); }
.seg { display: inline-flex; flex-wrap: wrap; max-width: 100%; padding: 3px; border-radius: 12px; background: var(--jt-chip); border: 1px solid var(--jt-line); }
.seg button { border: 0; background: none; cursor: pointer; padding: 8px 14px; border-radius: 9px; font-weight: 600; font-size: 14px; color: var(--jt-muted); }
.seg button.on { background: var(--jt-accent); color: var(--jt-on-accent); }
.switch { position: relative; width: 50px; height: 30px; border-radius: 15px; border: 0; cursor: pointer; background: color-mix(in srgb, var(--jt-text) 22%, transparent); flex: none; transition: background .2s; }
.switch::after { content: ""; position: absolute; top: 3px; left: 3px; width: 24px; height: 24px; border-radius: 50%; background: #fff; transition: transform .2s; box-shadow: 0 2px 6px rgba(0,0,0,.3); }
.switch.on { background: var(--jt-accent); }
.switch.on::after { transform: translateX(20px); }
.btns { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }

.btn { display: inline-flex; align-items: center; justify-content: center; gap: 8px; height: 42px; padding: 0 18px; border-radius: 21px; border: 1px solid var(--jt-line);
  background: var(--jt-chip); color: var(--jt-text); cursor: pointer; font-weight: 600; font-size: 15px; white-space: nowrap; }
.btn:hover { background: color-mix(in srgb, var(--jt-text) 15%, transparent); }
.btn svg { width: 20px; height: 20px; }
.btn.primary { background: var(--jt-accent); border-color: transparent; color: var(--jt-on-accent); box-shadow: 0 6px 20px color-mix(in srgb, var(--jt-accent) 40%, transparent); }
.btn.primary:hover { filter: brightness(1.08); }
.btn.on { border-color: color-mix(in srgb, var(--jt-accent) 70%, transparent); color: var(--jt-accent); }

/* ---------------------------------------------------------------- player bar */
.player { position: relative; z-index: 6; flex: none;
  padding: 2px calc(12px + var(--jt-inset-right)) calc(8px + var(--jt-inset-bottom)) calc(12px + var(--jt-inset-left));
  background: var(--jt-surface-strong); -webkit-backdrop-filter: var(--jt-blur); backdrop-filter: var(--jt-blur);
  border-top: 1px solid var(--jt-line); box-shadow: 0 -10px 30px rgba(0,0,0,.25); }
/* phone: the seek row (time · slider · time · TV) on top, then artwork + titles + the buttons */
.pl-grid { display: grid; grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: "seek tv" "left ctrls"; column-gap: 10px; align-items: center; }
.pl-center { display: contents; }
.pl-left { grid-area: left; display: flex; align-items: center; gap: 10px; min-width: 0; min-height: 56px; }
.pl-ctrls { grid-area: ctrls; display: flex; align-items: center; justify-content: flex-end; }
.seekrow { grid-area: seek; display: flex; align-items: center; gap: 8px; height: 30px; min-width: 0; font-size: 11.5px; color: var(--jt-muted); font-variant-numeric: tabular-nums; }
.seekrow .seekbox { position: relative; flex: 1; height: 16px; min-width: 60px; }
.pl-right { grid-area: tv; display: flex; justify-content: flex-end; }
.pl-art { width: 46px; height: 46px; border-radius: 10px; overflow: hidden; flex: none; position: relative;
  background: linear-gradient(160deg, hsl(var(--h, 220) 45% 32%), hsl(calc(var(--h, 220) + 40) 50% 16%)); cursor: pointer; border: 0; padding: 0;
  display: flex; align-items: center; justify-content: center; color: var(--jt-muted); }
.pl-art img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; }
.pl-art img.broken { display: none; }
.pl-text { min-width: 0; cursor: pointer; }
.pl-title { font-weight: 700; font-size: 15px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.pl-sub { font-size: 13px; color: var(--jt-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-top: 2px; }
/* a failed start: the reason on a row of its own, full width (two lines on a phone), above the usual idle row */
.player.idle.failed .pl-grid { grid-template-areas: "err err" "left ctrls"; row-gap: 6px; }
.pl-err { grid-area: err; font-size: 13px; line-height: 1.3; color: var(--jt-bad); padding: 0 2px; }
.pl-busy { width: 48px; height: 48px; margin: 0 4px; display: flex; align-items: center; justify-content: center; flex: none; }
.pl-busy::before { content: ""; width: 26px; height: 26px; border-radius: 50%; border: 3px solid var(--jt-line); border-top-color: var(--jt-accent); animation: spin .9s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .pl-busy::before { animation-duration: 2.4s; } }
.pl-ctrls .icon-btn { width: 40px; height: 40px; }
.pl-ctrls .icon-btn svg { width: 24px; height: 24px; }
.pl-ctrls .icon-btn.big { width: 48px; height: 48px; background: var(--jt-text); color: var(--primary-background-color, #111); margin: 0 4px; }
.pl-ctrls .icon-btn.big:hover { filter: brightness(.92); }
.pl-ctrls .icon-btn.big svg { width: 28px; height: 28px; }
.tvchip { display: inline-flex; align-items: center; gap: 6px; height: 30px; padding: 0 9px 0 9px; border-radius: 15px; border: 1px solid var(--jt-line);
  background: var(--jt-chip); cursor: pointer; font-size: 13px; font-weight: 600; white-space: nowrap; color: var(--jt-text); }
.tvchip svg { width: 16px; height: 16px; color: var(--jt-accent); }
.tvchip svg.caret { width: 14px; height: 14px; color: var(--jt-muted); margin-left: -3px; }
.player.idle { padding-top: 8px; }
.player.idle .pl-grid { grid-template-areas: "left ctrls"; }
.player.idle .pl-title { font-size: 14.5px; }
.pl-sub.hint { white-space: normal; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; line-height: 1.3; }
.player.idle .pl-ctrls { gap: 8px; }

input[type=range].seek { -webkit-appearance: none; appearance: none; position: absolute; left: 0; right: 0; top: 0; width: 100%; height: 16px; margin: 0;
  background: transparent; cursor: pointer; touch-action: none; }
input[type=range].seek:disabled { cursor: default; }
input[type=range].seek::-webkit-slider-runnable-track { height: 4px; border-radius: 2px;
  background: linear-gradient(to right, var(--jt-accent) var(--pct, 0%), color-mix(in srgb, var(--jt-text) 20%, transparent) var(--pct, 0%)); }
input[type=range].seek::-moz-range-track { height: 4px; border-radius: 2px; background: color-mix(in srgb, var(--jt-text) 20%, transparent); }
input[type=range].seek::-moz-range-progress { height: 4px; border-radius: 2px; background: var(--jt-accent); }
input[type=range].seek::-webkit-slider-thumb { -webkit-appearance: none; width: 14px; height: 14px; margin-top: -5px; border-radius: 50%; background: #fff;
  box-shadow: 0 1px 6px rgba(0,0,0,.4); border: 0; }
input[type=range].seek::-moz-range-thumb { width: 14px; height: 14px; border-radius: 50%; background: #fff; border: 0; }
input[type=range].seek:disabled::-webkit-slider-thumb { opacity: 0; }
input[type=range].seek:disabled::-moz-range-thumb { opacity: 0; }

@container app (min-width: ${WIDE_MIN}px) {
  /* desktop: artwork + titles | buttons over the slider | TV (the Music Assistant bar) */
  .player { padding: 10px 24px calc(10px + var(--jt-inset-bottom)); }
  .pl-grid { grid-template-columns: minmax(0, 1fr) minmax(340px, 1.3fr) minmax(0, 1fr); grid-template-areas: "left center right"; column-gap: 24px; }
  .pl-center { grid-area: center; display: flex; flex-direction: column; align-items: center; gap: 2px; min-width: 0; }
  .seekrow { width: 100%; height: 22px; font-size: 12px; }
  .pl-left { gap: 14px; min-height: 64px; }
  .pl-art { width: 60px; height: 60px; }
  .pl-title { font-size: 16px; }
  .pl-sub { font-size: 13.5px; }
  .pl-right { grid-area: right; }
  .player.idle .pl-grid { grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: "left ctrls"; }
}

/* ---------------------------------------------------------------- popover (TV menu) */
.pop { position: absolute; z-index: 30; min-width: 200px; padding: 6px; border-radius: 14px; background: var(--jt-surface-strong);
  border: 1px solid var(--jt-line); -webkit-backdrop-filter: var(--jt-blur); backdrop-filter: var(--jt-blur); box-shadow: 0 16px 40px rgba(0,0,0,.45); }
.pop button { display: flex; width: 100%; align-items: center; gap: 10px; border: 0; background: none; padding: 10px 12px; border-radius: 10px; cursor: pointer; font-size: 15px; text-align: left; }
.pop button:hover { background: var(--jt-hover); }
.pop button svg { width: 20px; height: 20px; color: var(--jt-accent); }
.pop button .ck { margin-left: auto; }
.pop-cover { position: absolute; inset: 0; z-index: 29; }

/* ---------------------------------------------------------------- details sheet */
.backdrop { position: absolute; inset: 0; z-index: 20; background: rgba(0,0,0,.5); -webkit-backdrop-filter: blur(6px); backdrop-filter: blur(6px);
  opacity: 0; transition: opacity .22s ease; }
.backdrop.show { opacity: 1; }
.sheet { position: absolute; z-index: 21; left: 0; right: 0; bottom: 0; max-height: calc(100% - 28px - var(--jt-inset-top)); overflow-y: auto; overscroll-behavior: contain;
  border-radius: 22px 22px 0 0; background: var(--jt-surface-strong); -webkit-backdrop-filter: blur(30px) saturate(160%); backdrop-filter: blur(30px) saturate(160%);
  border: 1px solid var(--jt-line); border-bottom: 0; box-shadow: 0 -20px 60px rgba(0,0,0,.5);
  transform: translateY(100%); transition: transform .28s cubic-bezier(.2,.8,.2,1); scrollbar-width: thin; }
.sheet.show { transform: none; }
@container app (min-width: ${WIDE_MIN}px) {
  .sheet { left: 50%; top: 50%; bottom: auto; right: auto; width: min(920px, calc(100% - 80px)); max-height: min(88%, 900px); border-radius: 22px; border-bottom: 1px solid var(--jt-line);
    transform: translate(-50%, -46%) scale(.98); opacity: 0; transition: transform .22s ease, opacity .22s ease; }
  .sheet.show { transform: translate(-50%, -50%); opacity: 1; }
}
.grab { position: absolute; left: 50%; top: 8px; z-index: 4; width: 40px; height: 5px; margin-left: -20px; border-radius: 3px; background: rgba(255,255,255,.6); }
@container app (min-width: ${WIDE_MIN}px) { .grab { display: none; } }
.sheet-top { position: sticky; top: 0; z-index: 5; height: 0; }
.sheet .x { position: absolute; right: 12px; top: 12px; background: rgba(10,12,16,.55); color: #fff; -webkit-backdrop-filter: blur(10px); backdrop-filter: blur(10px); }
.hero { position: relative; height: 190px; overflow: hidden;
  background: linear-gradient(160deg, hsl(var(--h, 220) 45% 32%), hsl(calc(var(--h, 220) + 40) 50% 16%)); }
.hero img { width: 100%; height: 100%; object-fit: cover; display: block; }
.hero img.broken { display: none; }
.hero.ambient img { filter: blur(18px) saturate(1.6); transform: scale(1.3); object-position: 50% 30%; }
.hero::after { content: ""; position: absolute; inset: 0; background: linear-gradient(to bottom, rgba(0,0,0,.05) 30%, var(--jt-surface-strong)); }
@container app (min-width: ${WIDE_MIN}px) { .hero { height: 260px; } }
.d-head { position: relative; z-index: 2; display: flex; gap: 16px; padding: 0 var(--jt-gutter); margin-top: -78px; align-items: flex-end; }
.d-poster { width: 112px; flex: none; aspect-ratio: 2 / 3; border-radius: 12px; overflow: hidden; box-shadow: 0 12px 30px rgba(0,0,0,.5); position: relative;
  background: linear-gradient(160deg, hsl(var(--h, 220) 45% 32%), hsl(calc(var(--h, 220) + 40) 50% 16%)); border: 1px solid rgba(255,255,255,.12); }
.d-poster img { width: 100%; height: 100%; object-fit: cover; display: block; }
.d-poster img.broken { display: none; }
@container app (min-width: ${WIDE_MIN}px) { .d-poster { width: 150px; } .d-head { margin-top: -110px; padding: 0 28px; gap: 22px; } }
.d-titles { min-width: 0; padding-bottom: 4px; }
.d-titles h2 { margin: 0; font-size: 22px; line-height: 1.2; font-weight: 800; }
@container app (min-width: ${WIDE_MIN}px) { .d-titles h2 { font-size: 28px; } }
.d-titles .orig { margin-top: 4px; color: var(--jt-muted); font-size: 14px; }
.d-facts { margin-top: 8px; font-size: 14px; font-weight: 600; display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: center; }
.d-facts .star { color: var(--jt-star); display: inline-flex; align-items: center; gap: 3px; }
.d-facts .star svg { width: 16px; height: 16px; }
.d-facts .sep { color: var(--jt-muted); }
.d-facts .ongoing { color: var(--jt-ok); }
.d-body { padding: 14px var(--jt-gutter) calc(24px + var(--jt-inset-bottom)); }
@container app (min-width: ${WIDE_MIN}px) { .d-body { padding: 18px 28px 28px; } }
.d-progress { color: var(--jt-muted); font-size: 13.5px; margin-bottom: 12px; }
.d-progress.d-error { color: var(--jt-bad); }
.d-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; }
.d-actions .btn.primary { flex: 1 1 100%; height: 48px; font-size: 16px; }
@container app (min-width: ${WIDE_MIN}px) { .d-actions .btn.primary { flex: 0 0 auto; padding: 0 26px; } }
.d-genres { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; }
.d-genres span { font-size: 13px; padding: 5px 11px; border-radius: 14px; background: var(--jt-chip); border: 1px solid var(--jt-line); }
.d-desc { font-size: 15px; line-height: 1.55; color: color-mix(in srgb, var(--jt-text) 88%, transparent); }
.d-desc.clamp { display: -webkit-box; -webkit-line-clamp: 5; -webkit-box-orient: vertical; overflow: hidden; }
.d-more { border: 0; background: none; color: var(--jt-accent); font-weight: 600; padding: 6px 0; cursor: pointer; }
.d-skel { height: 14px; border-radius: 7px; background: var(--jt-chip); margin: 10px 0; }
.seasons { margin-top: 18px; border-top: 1px solid var(--jt-line); }
.season { border-bottom: 1px solid var(--jt-line); }
.season > button { display: flex; width: 100%; align-items: center; gap: 10px; border: 0; background: none; padding: 14px 2px; cursor: pointer; text-align: left; }
.season > button .lbl { font-weight: 700; font-size: 15px; flex: 1; min-width: 0; }
.season > button .cnt { color: var(--jt-muted); font-size: 13px; }
.season > button svg { width: 22px; height: 22px; color: var(--jt-muted); transition: transform .2s; }
.season.open > button svg { transform: rotate(180deg); }
.eps { display: grid; grid-template-columns: repeat(auto-fill, minmax(58px, 1fr)); gap: 8px; padding: 0 0 16px; }
.ep { position: relative; height: 40px; border-radius: 10px; border: 1px solid var(--jt-line); background: var(--jt-chip); cursor: pointer; font-weight: 600; font-size: 14px;
  display: flex; align-items: center; justify-content: center; gap: 2px; overflow: hidden; padding: 0 4px; white-space: nowrap; }
.ep:hover { background: color-mix(in srgb, var(--jt-text) 15%, transparent); }
.ep svg { width: 14px; height: 14px; }
.ep.w { color: var(--jt-muted); background: transparent; }
.ep.w svg { color: var(--jt-ok); }
.ep.c { background: var(--jt-accent); color: var(--jt-on-accent); border-color: transparent; }
.ep .pr { position: absolute; left: 0; bottom: 0; height: 3px; background: var(--jt-accent); }
.ep.film { grid-column: span 2; }

/* ---------------------------------------------------------------- toast */
.toast { position: absolute; left: 50%; bottom: calc(var(--player-h, 72px) + 14px); z-index: 40; transform: translate(-50%, 12px); opacity: 0;
  max-width: calc(100% - 32px); padding: 11px 18px; border-radius: 14px; font-size: 14px; font-weight: 600; pointer-events: none;
  background: var(--jt-surface-strong); border: 1px solid var(--jt-line); -webkit-backdrop-filter: var(--jt-blur); backdrop-filter: var(--jt-blur);
  box-shadow: 0 10px 30px rgba(0,0,0,.4); transition: opacity .2s, transform .2s; }
.toast.show { opacity: 1; transform: translate(-50%, 0); }
.toast.err { border-color: color-mix(in srgb, var(--jt-bad) 70%, transparent); }
`;

// ------------------------------------------------------------------------------------------------ small helpers
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fold = (s) => String(s ?? "").toLowerCase().replace(/ё/g, "е").replace(/\s+/g, " ").trim();
const icon = (name, cls = "") => `<svg class="i ${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;
const hue = (s) => {
  let h = 0;
  for (const c of String(s || "")) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return h % 360;
};
const initials = (t) => esc(String(t || "?").slice(0, 28));
const clampPct = (p) => Math.max(0, Math.min(100, Number(p) || 0));
const fmtTime = (sec) => {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = String(sec % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
};
const pluralRu = (n, one, few, many) => {
  const a = Math.abs(n) % 100;
  const b = a % 10;
  if (a > 10 && a < 20) return many;
  if (b > 1 && b < 5) return few;
  if (b === 1) return one;
  return many;
};
const isHttpsPage = () => typeof location !== "undefined" && location.protocol === "https:";

/** The image URLs of an item: the upstream HTTPS artwork first (`poster_https`, pushed by the service), the proxy as
 * the fallback — over HTTPS the plain-http proxy would be mixed content, so it is never tried there. */
function imageUrls(item, kind = "poster") {
  if (!item) return ["", ""];
  const https = kind === "banner" ? item.banner_https || item.poster_https : item.poster_https;
  const plain = kind === "banner" ? item.banner || item.poster : item.poster;
  const primary = https || (isHttpsPage() && plain && plain.startsWith("http:") ? "" : plain) || "";
  const fallback = primary === plain || (isHttpsPage() && String(plain || "").startsWith("http:")) ? "" : plain || "";
  return [primary, fallback];
}
const imgTag = (item, kind = "poster", extra = "") => {
  const [src, fb] = imageUrls(item, kind);
  if (!src) return "";
  return `<img src="${esc(src)}" ${fb ? `data-fallback="${esc(fb)}"` : ""} alt="" loading="lazy" decoding="async" draggable="false" ${extra}>`;
};

// ------------------------------------------------------------------------------------------------ catalog query
// The JS twin of core/browse.py (parse_query / canonical / toggle): `genre=a,b;type=c;year=2024;sort=name;page=2;q=…`
function parseQuery(text) {
  const d = { genre: [], type: [], year: [], sort: "", page: 1, q: "" };
  const raw = ["unknown", "unavailable", "none"].includes(String(text ?? "").toLowerCase()) ? "" : String(text ?? "");
  for (const part of raw.split(";")) {
    const i = part.indexOf("=");
    if (i < 0) continue;
    const name = part.slice(0, i).trim().toLowerCase();
    const val = part.slice(i + 1).trim();
    const list = () => val.split(",").map((v) => v.trim()).filter(Boolean);
    if (name === "genre" || name === "type" || name === "year") d[name] = list();
    else if (name === "sort") d.sort = val.toLowerCase();
    else if (name === "page") d.page = parseInt(val, 10) > 0 ? parseInt(val, 10) : 1;
    else if (name === "q") d.q = val;
  }
  return d;
}
function canonicalQuery(d) {
  const parts = [];
  for (const k of ["genre", "type", "year"]) if (d[k].length) parts.push(`${k}=${d[k].join(",")}`);
  if (d.sort && d.sort !== "rating") parts.push(`sort=${d.sort}`);
  if (d.page > 1) parts.push(`page=${d.page}`);
  if (d.q) parts.push(`q=${d.q}`);
  return parts.join(";");
}
function toggleQuery(text, kind, key) {
  const d = parseQuery(text);
  if (kind === "reset") return "";
  if (kind === "page") {
    const p = parseInt(key, 10);
    if (p > 0) d.page = p;
    return canonicalQuery(d);
  }
  if (!/^[a-z0-9-]{1,40}$/.test(key)) return canonicalQuery(d);
  if (kind === "sort") d.sort = d.sort === key ? "" : key;
  else if (["genre", "type", "year"].includes(kind)) d[kind] = d[kind].includes(key) ? d[kind].filter((k) => k !== key) : [...d[kind], key];
  else return canonicalQuery(d);
  d.page = 1;
  return canonicalQuery(d);
}

// ------------------------------------------------------------------------------------------------ the panel
class JutsuAnimePanel extends HTMLElement {
  constructor() {
    super();
    this._hass = null;
    this._narrow = false;
    this._route = null;
    this._panel = null;
    this._built = false;
    this._sig = {}; // region -> last rendered signature
    this._tiles = new Map(); // tile key -> {item, row}
    this._expanded = new Set(); // wide rows showing every tile
    this._libraryOpen = this._load("libraryOpen", false);
    this._searchOpen = false;
    this._q = null; // search text (null = not initialised from the helper yet)
    this._wish = null;
    this._sheet = null; // {slug, path, item, descOpen, epsOpen, season}
    this._pendingQuery = null; // catalog text sent but not reflected by the helper yet
    this._follow = new Map(); // slug -> {value, at}: optimistic follow state
    this._seekDrag = null; // position (s) while the slider is dragged
    this._seekHold = null; // {pos, until}: the position we jumped to, until the service catches up
    this._pendingStart = null; // {at, slug, title, episode, episodeId, target, art, seen}: a play press the service has not reported yet
    this._pendingMs = START_PENDING_MS;
    this._failSeen = undefined; // {at, t}: the failed start last seen (its `at`) and when this panel saw it arrive
    this._cols = 6;
    this._scrollByTab = {};
    this._autoCatalog = false;
    this._timers = {};
  }

  // ---- properties Home Assistant sets
  set hass(hass) {
    const prev = this._hass;
    this._hass = hass;
    if (!prev) {
      if (this._q === null) this._q = String(this._attrs("search_results").query || "");
      if (this._wish === null) this._wish = "";
    } else if (prev.states && hass && hass.states) {
      // HA hands every panel a new `hass` on any state change in the house: re-render only when one of ours changed
      // (HA replaces a state object when it changes and keeps the others, so identity is enough)
      const ids = Object.values(this.E);
      if (!ids.some((id) => prev.states[id] !== hass.states[id])) return;
    }
    this._schedule();
  }
  get hass() {
    return this._hass;
  }
  set narrow(v) {
    this._narrow = !!v;
    this._schedule();
  }
  get narrow() {
    return this._narrow;
  }
  set route(v) {
    this._route = v;
    this._schedule();
  }
  get route() {
    return this._route;
  }
  set panel(v) {
    this._panel = v;
    this._ensureBuilt();
    this._schedule();
  }
  get panel() {
    return this._panel;
  }

  get _cfg() {
    return (this._panel && this._panel.config) || {};
  }
  get E() {
    return this._cfg.entities || {};
  }
  get L() {
    return STRINGS[this._cfg.lang] || STRINGS.en;
  }
  t(key, vars = {}) {
    const s = this.L[key] ?? STRINGS.en[key] ?? key;
    return s.replace(/\{(\w+)\}/g, (_, k) => (vars[k] ?? ""));
  }
  _st(key) {
    const id = this.E[key];
    return (id && this._hass && this._hass.states[id]) || null;
  }
  _attrs(key) {
    const s = this._st(key);
    return (s && s.attributes) || {};
  }
  _load(k, dflt) {
    try {
      const v = localStorage.getItem(`jutsu-tv.${k}`);
      return v === null ? dflt : JSON.parse(v);
    } catch (e) {
      return dflt;
    }
  }
  _save(k, v) {
    try {
      localStorage.setItem(`jutsu-tv.${k}`, JSON.stringify(v));
    } catch (e) {
      /* private mode: per-viewer conveniences only */
    }
  }

  // ---- lifecycle
  connectedCallback() {
    for (const p of ["hass", "narrow", "route", "panel"]) {
      // properties set before the element was upgraded shadow the accessors: re-apply them
      if (Object.prototype.hasOwnProperty.call(this, p)) {
        const v = this[p];
        delete this[p];
        this[p] = v;
      }
    }
    this._connected = true;
    this._onLocation = () => this._schedule();
    window.addEventListener("location-changed", this._onLocation);
    window.addEventListener("popstate", this._onLocation);
    this._onKey = (e) => {
      if (e.key === "Escape") {
        if (this._pop) this._closePop();
        else if (this._sheet) this._closeDetails();
      }
    };
    window.addEventListener("keydown", this._onKey);
    this._tick = setInterval(() => this._tickPlayer(), 1000);
    this._ro = new ResizeObserver(() => this._measure());
    if (this._built) this._observe();
    else this._ensureBuilt();
    this._schedule();
  }
  /** The shell's texts depend on the panel config's language: it is built once the config is there. */
  _ensureBuilt() {
    if (!this._connected || this._built || !this._panel) return;
    this._build();
    this._observe();
  }
  _observe() {
    this._ro.observe(this._root.querySelector(".scroller"));
    this._ro.observe(this._root.querySelector(".player"));
  }
  disconnectedCallback() {
    this._connected = false;
    window.removeEventListener("location-changed", this._onLocation);
    window.removeEventListener("popstate", this._onLocation);
    window.removeEventListener("keydown", this._onKey);
    clearInterval(this._tick);
    if (this._ro) this._ro.disconnect();
  }

  _build() {
    this._built = true;
    const root = this.attachShadow({ mode: "open" });
    this._root = root;
    root.innerHTML = `
      <style>${CSS}</style>
      <div class="app">
        <div class="scroller">
          <header class="top">
            <button class="icon-btn menu-btn" data-act="menu" aria-label="${esc(this.t("menu"))}">${icon("menu")}</button>
            <div class="brand"><span class="dot"></span>${esc(this.t("title"))}</div>
            <button class="icon-btn search-toggle" data-act="search-open" aria-label="${esc(this.t("search"))}">${icon("search")}</button>
            <label class="search">${icon("search")}
              <input type="search" enterkeyhint="search" autocomplete="off" spellcheck="false" placeholder="${esc(this.t("search"))}" aria-label="${esc(this.t("search"))}">
              <button class="icon-btn small search-x" data-act="search-x" aria-label="${esc(this.t("clear"))}">${icon("close")}</button>
            </label>
            <nav class="tabs" role="tablist">
              ${this._tabBtn("home", "home")}${this._tabBtn("catalog", "grid")}${this._tabBtn("settings", "cog")}
            </nav>
          </header>
          <main>
            <div class="view" data-view="home">
              <div class="home-note"></div>
              ${["found", "queue", "new", "foryou", "recs", "recent", "following", "library"].map((r) => this._rowShell(r)).join("")}
            </div>
            <div class="view" data-view="catalog"><div class="filters"></div><div class="cat-results"></div></div>
            <div class="view" data-view="settings">
              <div class="cards">
                <div class="card" data-card="playback"></div>
                <div class="card" data-card="account"></div>
                <div class="card" data-card="service"></div>
              </div>
            </div>
            <footer class="credit"><a href="${AUTHOR_URL}" target="_blank" rel="noopener">${icon("github")}<span>Jutsu TV · github.com/kleinpimmel</span></a></footer>
          </main>
        </div>
        <div class="player"></div>
        <div class="sheet-layer"></div>
        <div class="toast" role="status" aria-live="polite"></div>
      </div>`;
    const input = root.querySelector(".search input");
    input.addEventListener("input", () => this._onSearchInput(input.value));
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        this._commitSearch(true);
        input.blur();
      }
    });
    root.addEventListener("click", (e) => this._onClick(e));
    root.addEventListener("pointerdown", (e) => this._onPointerDown(e));
    root.addEventListener("pointerup", () => this._cancelPress());
    root.addEventListener("pointercancel", () => this._cancelPress());
    root.addEventListener("pointermove", (e) => this._onPointerMove(e));
    root.addEventListener("contextmenu", (e) => {
      if (e.target.closest && e.target.closest(".tile")) e.preventDefault();
    });
    root.addEventListener("keydown", (e) => {
      const tile = e.target.closest && e.target.closest(".tile");
      if (tile && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        this._tileTap(tile);
      }
    });
    root.addEventListener("error", (e) => this._onImgError(e), true);
    root.querySelector(".scroller").addEventListener("scroll", () => this._closePop(), { passive: true });
  }

  _tabBtn(tab, ic) {
    return `<button class="tab" role="tab" data-act="tab" data-tab="${tab}" aria-selected="false">${icon(ic)}<span>${esc(this.t(`tab_${tab}`))}</span></button>`;
  }
  _rowShell(row) {
    const wish =
      row === "foryou"
        ? `<label class="wish">${icon("magic")}<input type="text" enterkeyhint="go" autocomplete="off" placeholder="${esc(this.t("wish"))}"><span class="busy" hidden>${esc(this.t("picking"))}</span></label>`
        : "";
    return `<section class="row" data-row="${row}" hidden>
      <div class="row-head"><h2><span class="label"></span><span class="count" hidden></span></h2><span class="spacer"></span><span class="head-act"></span>${wish}</div>
      <div class="row-body"></div></section>`;
  }

  // ---- update loop
  _schedule() {
    if (this._raf || !this._built || !this._hass) return;
    this._raf = requestAnimationFrame(() => {
      this._raf = null;
      try {
        this._update();
      } catch (err) {
        console.error("jutsu-tv panel:", err); // eslint-disable-line no-console
      }
    });
  }
  _measure() {
    const sc = this._root.querySelector(".scroller");
    const w = sc.clientWidth;
    const wide = w >= WIDE_MIN;
    const cols = Math.max(1, Math.floor((w - 32 + 16) / (TILE_MIN + 16)));
    const ph = this._root.querySelector(".player").offsetHeight;
    this._root.querySelector(".app").style.setProperty("--player-h", `${ph}px`);
    if (cols !== this._cols || wide !== this._wide) {
      this._cols = cols;
      this._wide = wide;
      this._schedule();
    }
  }

  _base() {
    if (this._route && typeof this._route.prefix === "string" && this._route.prefix) return this._route.prefix;
    if (this._panel && this._panel.url_path) return `/${this._panel.url_path}`;
    return "/anime";
  }
  _tab() {
    const base = this._base();
    let rest = location.pathname.startsWith(base) ? location.pathname.slice(base.length) : "";
    rest = rest.replace(/^\/+/, "").split("/")[0];
    return ["catalog", "settings"].includes(rest) ? rest : "home";
  }
  _navigate(path, replace = false) {
    if (replace) history.replaceState(history.state, "", path);
    else history.pushState(null, "", path);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace } }));
  }

  _update() {
    const app = this._root.querySelector(".app");
    app.classList.toggle("narrow", !!this._narrow);
    const tab = this._tab();
    if (tab !== this._curTab) {
      const sc = this._root.querySelector(".scroller");
      if (this._curTab) this._scrollByTab[this._curTab] = sc.scrollTop;
      this._curTab = tab;
      for (const b of this._root.querySelectorAll(".tab")) b.setAttribute("aria-selected", String(b.dataset.tab === tab));
      for (const v of this._root.querySelectorAll(".view")) v.classList.toggle("active", v.dataset.view === tab);
      requestAnimationFrame(() => (sc.scrollTop = this._scrollByTab[tab] || 0));
    }
    this._renderHeader();
    if (tab === "home") this._renderHome();
    if (tab === "catalog") this._renderCatalog();
    if (tab === "settings") this._renderSettings();
    this._renderPlayer();
    this._syncSheetWithUrl();
    this._renderSheet();
  }

  _renderHeader() {
    const header = this._root.querySelector("header.top");
    const input = this._root.querySelector(".search input");
    if (this._q && this._root.activeElement !== input && input.value !== this._q) input.value = this._q;
    header.classList.toggle("searching", this._searchOpen || !!this._q);
    this._root.querySelector(".search").classList.toggle("has-text", !!this._q);
  }

  // ------------------------------------------------------------------------------------------------ search
  _onSearchInput(v) {
    this._q = v;
    this._renderHeader();
    if (this._tab() !== "home" && v) this._navigate(`${this._base()}/home`);
    clearTimeout(this._timers.search);
    this._timers.search = setTimeout(() => this._commitSearch(), SEARCH_DEBOUNCE_MS);
    this._sig.home = null;
    this._schedule();
  }
  _commitSearch(now = false) {
    clearTimeout(this._timers.search);
    const v = (this._q || "").slice(0, 255);
    if (v === this._sentQ) return;
    this._sentQ = v;
    this._svc("search", { query: v }, null, true);
    if (now) this._schedule();
  }

  // ------------------------------------------------------------------------------------------------ home
  _filter(items) {
    const q = fold(this._q);
    if (q.length < 2) return items;
    return items.filter((it) => fold(it.title).includes(q) || fold(it.title_en).includes(q));
  }
  _following(it) {
    const o = this._follow.get(it.slug);
    if (o && Date.now() - o.at < 15000) return o.value;
    return !!it.following;
  }
  _libSubtitle(it) {
    if (it.current && it.current.episode_label) {
      const p = it.current.progress_pct;
      return p ? `${it.current.episode_label} · ${p}%` : it.current.episode_label;
    }
    const seasons = Array.isArray(it.seasons) ? it.seasons : [];
    const count = seasons.reduce((a, s) => a + (s.count || 0), 0);
    const watched = seasons.reduce((a, s) => a + (s.watched || 0), 0);
    if (count && watched >= count) return this.t("watched_all");
    if (watched) return this.t("watched_of", { w: watched, n: count });
    return it.blurb || it.title_en || "";
  }
  _allWatched(it) {
    const seasons = Array.isArray(it.seasons) ? it.seasons : [];
    const count = seasons.reduce((a, s) => a + (s.count || 0), 0);
    const watched = seasons.reduce((a, s) => a + (s.watched || 0), 0);
    return count > 0 && watched >= count;
  }

  _homeRows() {
    const lib = this._attrs("library");
    const items = Array.isArray(lib.items) ? lib.items : [];
    const byTitle = (a, b) => String(a.title || "").localeCompare(String(b.title || ""), "ru");
    const searching = fold(this._q).length >= 2;
    const rows = {};
    if (searching) {
      const res = this._attrs("search_results");
      const fresh = this._st("search_results") && fold(res.query) === fold(this._q);
      rows.found = {
        loading: !fresh,
        items: fresh ? (res.items || []).map((it) => ({ ...it, sub: it.blurb || it.title_en || "" })) : [],
        empty: fresh ? this.t("nothing_found") : "",
      };
    }
    rows.queue = {
      items: this._filter(lib.queue || []).map((it) => ({
        ...it,
        sub: it.episode_label ? (it.progress_pct ? `${it.episode_label} · ${it.progress_pct}%` : it.episode_label) : this._libSubtitle(it),
        progress: it.progress_pct,
        path: it.episode_path,
      })),
    };
    rows.new = {
      items: this._filter(lib.new_episodes || []).map((it) => ({ ...it, sub: it.episode_label || "", path: it.episode_path, isNew: true })),
    };
    const recs = this._attrs("recommendations");
    rows.foryou = {
      items: this._filter(recs.items || []).map((it) => ({ ...it, sub: it.why || it.blurb || "" })),
      always: !!this._st("recommendations"),
    };
    rows.recs = { items: this._filter(lib.recommendations || []).map((it) => ({ ...it, sub: it.blurb || "" })) };
    rows.recent = {
      items: this._filter(this._attrs("recent").items || []).map((it) => ({
        ...it,
        sub: it.episode_label ? `${it.episode_label}${it.progress_pct >= 100 ? " · ✓" : it.progress_pct ? ` · ${it.progress_pct}%` : ""}` : "",
        progress: it.progress_pct < 100 ? it.progress_pct : 0,
      })),
    };
    const lab = (it) => ({ ...it, sub: this._libSubtitle(it), progress: it.current ? it.current.progress_pct : 0, done: this._allWatched(it) });
    rows.following = { items: this._filter(items.filter((it) => this._following(it)).sort(byTitle)).map(lab) };
    rows.library = {
      items: this._filter([...items].sort(byTitle)).map(lab),
      collapsible: true,
      total: items.length,
    };
    return rows;
  }

  _renderHome() {
    const libState = this._st("library");
    const note = this._root.querySelector(".home-note");
    const rows = this._homeRows();
    const anything = Object.values(rows).some((r) => r.items && r.items.length);
    const login = this._st("login");
    const link = (cls, glyph, key) =>
      `<a class="note ${cls}" data-act="account" href="${ACCOUNT_URL}">${icon(glyph)}<span>${esc(this.t(key))}</span></a>`;
    // first-run and recovery hints come first: no TV to play on yet, the jut.su session is signed out
    const hints =
      (this._targets().length ? "" : link("", "tv", "no_tv")) +
      (login && login.state === "off" ? link("error", "alert", "set_session_bad") : "");
    const noteHtml = !libState
      ? `<div class="note error">${icon("alert")}<span>${esc(this.t("no_service", { e: this.E.library }))}</span></div>`
      : hints +
        (!anything && !rows.found ? `<div class="note">${icon("magic")}<span>${esc(this.t("empty_home"))}</span></div>` : "");
    if (note.innerHTML !== noteHtml) note.innerHTML = noteHtml;
    const searching = !!rows.found;
    for (const name of ["found", "queue", "new", "foryou", "recs", "recent", "following", "library"]) {
      const sec = this._root.querySelector(`section.row[data-row="${name}"]`);
      const row = rows[name];
      const visible = !!row && (row.items.length > 0 || row.loading || (row.empty && name === "found") || (name === "foryou" && row.always && !searching));
      sec.hidden = !visible;
      if (!visible) continue;
      this._renderRow(sec, name, row);
    }
  }

  _renderRow(sec, name, row) {
    const labels = { found: "row_found", queue: "row_queue", new: "row_new", foryou: "row_foryou", recs: "row_recs", recent: "row_recent", following: "row_following", library: "row_library" };
    const open = name !== "library" || this._libraryOpen || fold(this._q).length >= 2;
    const limit = this._wide && name !== "library" && name !== "found" && !this._expanded.has(name) ? this._cols * ROWS_COLLAPSED : Infinity;
    const count = row.collapsible ? row.items.length : row.items.length;
    const sig = JSON.stringify([name, row, open, limit, this._wide, this._expanded.has(name), [...this._follow.entries()]]);
    if (this._sig[`row:${name}`] === sig) return;
    this._sig[`row:${name}`] = sig;
    sec.querySelector(".label").textContent = this.t(labels[name]);
    const cnt = sec.querySelector(".count");
    cnt.hidden = !count || name === "foryou";
    cnt.textContent = String(count);
    const act = sec.querySelector(".head-act");
    let actHtml = "";
    if (row.collapsible) {
      actHtml = `<button class="link collapse-btn ${open ? "open" : ""}" data-act="library-toggle">${esc(open ? this.t("show_less") : this.t("show_all"))}${icon("down")}</button>`;
    } else if (this._wide && row.items.length > this._cols * ROWS_COLLAPSED && name !== "found") {
      actHtml = `<button class="link" data-act="row-expand" data-row="${name}">${esc(this._expanded.has(name) ? this.t("show_less") : this.t("show_all"))}</button>`;
    }
    if (act.innerHTML !== actHtml) act.innerHTML = actHtml;
    if (name === "foryou") this._renderWish(sec);
    const body = sec.querySelector(".row-body");
    const prev = body.querySelector(".tiles");
    const left = prev ? prev.scrollLeft : 0;
    if (!open) {
      body.innerHTML = "";
      return;
    }
    let html;
    if (row.loading) html = `<div class="tiles">${this._skeletonTiles(8)}</div>`;
    else if (!row.items.length) html = `<div class="inline-msg">${esc(row.empty || "")}</div>`;
    else {
      const cls = name === "library" ? "tiles grid-always" : `tiles ${this._expanded.has(name) ? "all" : ""}`;
      html = `<div class="${cls}" data-row="${name}">${row.items.map((it, i) => this._tileHtml(name, it, i, i >= limit)).join("")}</div>`;
    }
    body.innerHTML = html;
    const tiles = body.querySelector(".tiles");
    if (tiles && left) tiles.scrollLeft = left;
  }

  _renderWish(sec) {
    const input = sec.querySelector(".wish input");
    if (!input._wired) {
      input._wired = true;
      input.addEventListener("input", () => {
        this._wish = input.value;
        clearTimeout(this._timers.wish);
        this._timers.wish = setTimeout(() => this._commitWish(), WISH_DEBOUNCE_MS);
      });
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          this._commitWish();
          input.blur();
        }
      });
    }
    if (this._root.activeElement !== input && this._wish && input.value !== this._wish) input.value = this._wish;
    const recs = this._attrs("recommendations");
    const sent = this._sentWish;
    const busy = sent !== undefined && sent !== null && fold(sent) && fold(recs.query) !== fold(sent) && Date.now() - (this._wishAt || 0) < 90000;
    sec.querySelector(".wish .busy").hidden = !busy;
  }
  _commitWish() {
    clearTimeout(this._timers.wish);
    const v = (this._wish || "").slice(0, 255);
    if (v === this._sentWish) return;
    this._sentWish = v;
    this._wishAt = Date.now();
    this._svc("recommend", { text: v }, null, true);
    setTimeout(() => this._schedule(), 90500);
    this._sig["row:foryou"] = null;
    this._schedule();
  }

  _skeletonTiles(n) {
    return Array.from({ length: n }, () => `<div class="tile skeleton"><div class="poster"></div><div class="t"></div><div class="s"></div></div>`).join("");
  }

  _tileHtml(row, it, i, extra) {
    const key = `${row}:${i}`;
    this._tiles.set(key, { item: it, row });
    const rating = it.rating ? `<span class="badge rating">${icon("star")}${Number(it.rating).toFixed(1)}</span>` : "";
    const fav = this._following(it);
    const mark = it.done
      ? `<span class="badge mark done" title="${esc(this.t("watched_all"))}">${icon("check")}</span>`
      : fav
        ? `<span class="badge mark fav" title="${esc(this.t("row_following"))}">${icon("star")}</span>`
        : "";
    const bar = it.progress > 0 && it.progress < 100 ? `<span class="bar"><i style="width:${clampPct(it.progress)}%"></i></span>` : "";
    const title = esc(it.title || it.slug);
    return `<div class="tile ${extra ? "extra" : ""}" role="button" tabindex="0" data-key="${esc(key)}" aria-label="${title}" title="${esc(this.t("tile_hint"))}">
      <div class="poster" style="--h:${hue(it.slug)}"><span class="initials">${initials(it.title)}</span>${imgTag(it)}${rating}${mark}${bar}
        <button class="hover-play" data-act="tile-play" data-key="${esc(key)}" aria-label="${esc(this.t("play"))}" tabindex="-1">${icon("play")}</button></div>
      <div class="t">${title}</div><div class="s">${esc(it.sub || "")}</div></div>`;
  }

  // ------------------------------------------------------------------------------------------------ catalog
  _catalogText() {
    return this._pendingQuery !== null ? this._pendingQuery : String(this._attrs("catalog_results").query ?? "");
  }
  _renderCatalog() {
    if (this._pendingQuery !== null && String(this._attrs("catalog_results").query ?? "") === this._pendingQuery) this._pendingQuery = null;
    const text = this._catalogText();
    const d = parseQuery(text);
    const filters = this._attrs("catalog_filters");
    const res = this._attrs("catalog_results");
    const resState = this._st("catalog_results");
    const fresh = !!resState && this._pendingQuery === null;
    if (!this._autoCatalog && !text && this.E.catalog_results) {
      // first visit with nothing chosen: browse the top rated right away
      this._autoCatalog = true;
      this._setCatalog("sort=rating");
      return;
    }
    this._autoCatalog = true;
    const fsig = JSON.stringify([filters, text]);
    const fEl = this._root.querySelector(".filters");
    if (this._sig.filters !== fsig) {
      this._sig.filters = fsig;
      const lefts = [...fEl.querySelectorAll(".chips")].map((c) => c.scrollLeft);
      const rowsDef = [
        ["genre", "genres", "cat_genres"],
        ["type", "types", "cat_types"],
        ["year", "years", "cat_years"],
        ["sort", "sorts", "cat_sorts"],
      ];
      const any = d.genre.length || d.type.length || d.year.length || (d.sort && d.sort !== "rating");
      if (!this._st("catalog_filters")) {
        fEl.innerHTML = `<div class="note">${icon("alert")}<span>${esc(this.t("cat_no_filters"))}</span></div>`;
      } else {
        fEl.innerHTML = rowsDef
          .map(([kind, attr, label]) => {
            const opts = Array.isArray(filters[attr]) ? filters[attr] : [];
            if (!opts.length) return "";
            const chips = opts
              .map((o) => {
                const on = kind === "sort" ? o.key === (d.sort || "rating") : d[kind].includes(o.key);
                return `<button class="chip ${on ? "on" : ""}" data-act="cat" data-kind="${kind}" data-key="${esc(o.key)}" aria-pressed="${on}">${on && kind !== "sort" ? icon("check") : ""}${esc(o.label)}</button>`;
              })
              .join("");
            const reset = kind === "genre" && any ? `<button class="chip ghost" data-act="cat" data-kind="reset" data-key="">${icon("close")}${esc(this.t("cat_reset"))}</button>` : "";
            const lab = esc(this.t(label));
            return `<div class="frow"><div class="flabel out">${lab}</div><div class="chips"><span class="flabel in">${lab}</span>${reset}${chips}</div></div>`;
          })
          .join("");
        [...fEl.querySelectorAll(".chips")].forEach((c, i) => (c.scrollLeft = lefts[i] || 0));
      }
    }
    const items = fresh && Array.isArray(res.items) ? res.items : [];
    const rsig = JSON.stringify([fresh, res, this._cols, [...this._follow.entries()], text]);
    const rEl = this._root.querySelector(".cat-results");
    if (this._sig.results === rsig) return;
    this._sig.results = rsig;
    let html = "";
    if (fresh && res.error) html = `<div class="note error">${icon("alert")}<span>${esc(this.t("cat_error"))}</span></div>`;
    else if (!fresh) html = `<div class="cat-head"><h2>${esc(this.t("tab_catalog"))}</h2><span class="sub">${esc(this.t("searching"))}</span></div><div class="tiles grid-always">${this._skeletonTiles(12)}</div>`;
    else if (!items.length) html = `<div class="note">${icon("search")}<span>${esc(this.t("nothing_found"))}</span></div>`;
    else {
      const page = Number(res.page) || d.page || 1;
      const head = `<div class="cat-head"><h2>${esc(this.t("tab_catalog"))}</h2><span class="sub">${esc(this.t("cat_titles", { n: items.length }))} · ${esc(this.t("cat_page", { n: page }))}</span></div>`;
      const tiles = items
        .map((it, i) => this._tileHtml("cat", { ...it, sub: this._libSubtitle(it), progress: it.current ? it.current.progress_pct : 0, done: this._allWatched(it) }, i, false))
        .join("");
      const pager =
        page > 1 || res.has_next
          ? `<div class="pager">
              <button class="chip pg" data-act="cat" data-kind="page" data-key="${page - 1}" ${page > 1 ? "" : "hidden"}>${icon("left")}${esc(this.t("cat_prev"))}</button>
              <span class="num">${esc(this.t("cat_page", { n: page }))}</span>
              <button class="chip pg" data-act="cat" data-kind="page" data-key="${page + 1}" ${res.has_next ? "" : "hidden"}>${esc(this.t("cat_next"))}${icon("right")}</button></div>`
          : "";
      html = `${head}<div class="tiles grid-always">${tiles}</div>${pager}`;
    }
    rEl.innerHTML = html;
  }
  _setCatalog(text) {
    this._pendingQuery = text;
    this._sig.filters = null;
    this._sig.results = null;
    this._svc("browse_catalog", { query: text.slice(0, 255) }, null, true).then((ok) => {
      if (!ok && this._pendingQuery === text) {
        this._pendingQuery = null; // the call itself failed: show what the sensor has
        this._sig.results = null;
        this._schedule();
      }
    });
    this._schedule();
  }

  // ------------------------------------------------------------------------------------------------ settings
  _targets() {
    const list = Array.isArray(this._cfg.targets) ? this._cfg.targets : [];
    return list.map((x) => ({ key: x.key, option: x.name || x.key, label: x.name || x.key }));
  }
  _targetKey() {
    const sel = this._st("default_tv");
    const hit = sel ? this._targets().find((x) => x.option === sel.state) : null;
    return hit ? hit.key : this._cfg.default_target || "";
  }
  _targetLabel(key) {
    const hit = key ? this._targets().find((x) => x.key === key) : null;
    return hit ? hit.label : this.t("tv");
  }
  _renderSettings() {
    const np = this._attrs("now_playing");
    const autoplay = this._st("autoplay");
    const skipOpening = this._st("skip_opening");
    const skipEnding = this._st("skip_ending");
    const target = this._targetKey();
    const q = np.quality;
    const sig1 = JSON.stringify([
      target,
      autoplay && autoplay.state,
      skipOpening && skipOpening.state,
      skipEnding && skipEnding.state,
      q,
      this._targets(),
    ]);
    const pb = this._root.querySelector('[data-card="playback"]');
    if (this._sig.playback !== sig1) {
      this._sig.playback = sig1;
      pb.innerHTML = `<h3>${icon("tv")}${esc(this.t("set_playback"))}</h3>
        <div class="line"><div class="grow"><div class="k">${esc(this.t("set_tv"))}</div></div>
          <div class="seg">${this._targets()
            .map((tv) => `<button class="${tv.key === target ? "on" : ""}" data-act="tv-set" data-tv="${tv.key}">${esc(tv.label)}</button>`)
            .join("")}</div></div>
        <div class="line"><div class="grow"><div class="k">${esc(this.t("set_autoplay"))}</div><div class="v">${esc(this.t("set_autoplay_desc"))}</div></div>
          <button class="switch ${autoplay && autoplay.state === "on" ? "on" : ""}" data-act="autoplay" role="switch" aria-checked="${autoplay && autoplay.state === "on"}" aria-label="${esc(this.t("set_autoplay"))}"></button></div>
        <div class="line"><div class="grow"><div class="k">${esc(this.t("set_skip_opening"))}</div><div class="v">${esc(this.t("set_skip_opening_desc"))}</div></div>
          <button class="switch ${skipOpening && skipOpening.state === "on" ? "on" : ""}" data-act="skip-opening" role="switch" aria-checked="${skipOpening && skipOpening.state === "on"}" aria-label="${esc(this.t("set_skip_opening"))}"></button></div>
        <div class="line"><div class="grow"><div class="k">${esc(this.t("set_skip_ending"))}</div><div class="v">${esc(this.t("set_skip_ending_desc"))}</div></div>
          <button class="switch ${skipEnding && skipEnding.state === "on" ? "on" : ""}" data-act="skip-ending" role="switch" aria-checked="${skipEnding && skipEnding.state === "on"}" aria-label="${esc(this.t("set_skip_ending"))}"></button></div>
        <div class="line"><div class="grow"><div class="k">${esc(this.t("set_quality"))}</div><div class="v">${esc(this.t("set_quality_now", { q: q ? `${q}p` : this.t("set_quality_max") }))}</div></div></div>
        <div class="btns" style="margin-top:0">${QUALITIES.map((v) => `<button class="chip ${q === v ? "on" : ""}" data-act="quality" data-q="${v}">${v}p</button>`).join("")}</div>`;
    }
    const login = this._st("login");
    const loggedIn = !!login && login.state === "on";
    const stIcon = (ok) => `<svg class="i state ${ok ? "ok" : "bad"}" viewBox="0 0 24 24"><path d="${ok ? ICONS.ok : ICONS.alert}"/></svg>`;
    const sig2 = JSON.stringify([login && login.state]);
    if (this._sig.account !== sig2) {
      this._sig.account = sig2;
      this._root.querySelector('[data-card="account"]').innerHTML = `<h3>${icon("account")}${esc(this.t("set_account"))}</h3>
        <div class="line">${stIcon(loggedIn)}<div class="grow"><div class="k">${esc(loggedIn ? this.t("set_session_ok") : this.t("set_session_bad"))}</div></div>
          <a class="chip" data-act="signin" href="${ACCOUNT_URL}">${esc(this.t("set_signin"))}</a></div>`;
    }
    if (this._sig.service !== "built") {
      this._sig.service = "built";
      this._root.querySelector('[data-card="service"]').innerHTML = `<h3>${icon("sync")}${esc(this.t("set_library"))}</h3>
        <div class="btns"><button class="btn" data-act="relogin">${icon("login")}${esc(this.t("set_relogin"))}</button>
          <button class="btn" data-act="sync">${icon("sync")}${esc(this.t("set_sync"))}</button></div>
        <div class="v" style="margin-top:12px;color:var(--jt-muted);font-size:12px">${esc(this.t("set_panel", { v: this._cfg.version || PANEL_VERSION }))}</div>`;
    }
  }

  // ------------------------------------------------------------------------------------------------ player bar
  _playerModel() {
    const np = this._st("now_playing");
    const a = (np && np.attributes) || {};
    const mp = this._st("player");
    const mpa = (mp && mp.attributes) || {};
    const state = np ? np.state : mp ? mp.state : "off";
    const active = state === "playing" || state === "paused";
    if (active && this._pendingStart && !this._pendingStart.wasActive) this._pendingStart = null; // it plays: the press is answered
    const title = a.anime || a.title || mpa.media_series_title || mpa.media_title || "";
    const flags = Number(mpa.supported_features || 0);
    return {
      state,
      active,
      title,
      slug: a.slug || mpa.slug || "",
      episode: a.episode_label || mpa.media_artist || "",
      inApp: active && a.via === "app", // the TV's Jutsu app plays it: shown, not driven from here
      art: { poster_https: a.poster_https, poster: a.poster || mpa.entity_picture || "" },
      target: a.target || this._targetKey(),
      duration: Number(a.duration_s || mpa.media_duration || 0),
      position: Number(a.position_s ?? mpa.media_position ?? 0),
      updatedAt: a.position_updated_at || mpa.media_position_updated_at || null,
      canSeek: active && !!(flags & SEEK) && Number(a.duration_s || mpa.media_duration || 0) > 0,
      resumable: !active && !!title,
      start: active ? { phase: "" } : this._startModel(a.start || {}),
    };
  }
  /**
   * What is on its way to the TV: `start` of the now-playing sensor (the service: `starting` with `step` tv | video,
   * `failed` with `text` and `at`) merged with a play press made here that the service has not reported yet
   * (`waiting`). `phase` "" = nothing to show. Without it the bar would stay on «Continue ▶» from the press to
   * the picture and say nothing when the TV never woke. `app`: the episode was handed to the Jutsu app on the TV,
   * which plays it and keeps the progress itself; the service clears it when the app leaves the screen.
   */
  _startModel(st) {
    const now = Date.now();
    const p = this._pendingStart;
    if (p) {
      // the press ends when the service has spoken: it said `starting` and stopped saying it (it plays, or the start
      // was called off), or a failure arrived after the press. `_renderPlayer` ends a press nobody answered.
      const failedAfter = st.phase === "failed" && this._failSeen && this._failSeen.at === st.at && this._failSeen.t !== null && this._failSeen.t >= p.at;
      if (st.phase === "starting") p.seen = true;
      else if (p.seen || failedAfter || (st.phase === "app" && st.at && st.at !== p.appAt)) this._pendingStart = null;
    }
    const pend = this._pendingStart;
    if (st.phase === "starting")
      return { phase: "starting", step: st.step || "tv", slug: st.slug || "", title: st.anime || "", episode: st.episode_label || "", episodeId: st.episode_id || null, target: st.target || "", art: st, ttl: 0 };
    if (st.phase === "app" && !pend)
      return { phase: "app", step: "", slug: st.slug || "", title: st.anime || "", episode: st.episode_label || "", episodeId: st.episode_id || null, target: st.target || "", art: st, ttl: 0 };
    if (pend) return { phase: "waiting", step: "", slug: pend.slug || "", title: pend.title || "", episode: pend.episode || "", episodeId: pend.episodeId || null, target: pend.target || "", art: pend.art || {}, ttl: Math.max(1, this._pendingMs - (now - pend.at)) };
    if (st.phase === "failed" && st.at) {
      const live = this._failSeen && this._failSeen.at === st.at && this._failSeen.t !== null; // seen arriving: this device's clock decides
      const age = live ? now - this._failSeen.t : now - Date.parse(st.at);
      if (!(age > START_FAILED_MS))
        return { phase: "failed", step: "", slug: st.slug || "", title: st.anime || "", episode: st.episode_label || "", episodeId: st.episode_id || null, target: st.target || "", art: st, text: this._startReason(st), at: st.at, ttl: START_FAILED_MS - Math.max(0, age) };
    }
    return { phase: "" };
  }
  /** Why a start failed, in the panel's words (`error` = tv | player); the service's own line for anything else. */
  _startReason(st) {
    return st.error === "tv" ? this.t("start_err_tv") : st.error === "player" ? this.t("start_err_player") : st.text || "";
  }
  /** Toast a failed start once, when it arrives (or when the panel opens within its two minutes). */
  _noteFailedStart(st) {
    if (st.phase !== "failed" || !st.at) {
      if (this._failSeen === undefined) this._failSeen = { at: "", t: null };
      return;
    }
    if (this._failSeen && this._failSeen.at === st.at) return;
    const first = this._failSeen === undefined; // the panel has just loaded: the failure may be old
    this._failSeen = { at: st.at, t: first ? null : Date.now() };
    if (!first || !(Date.now() - Date.parse(st.at) > START_FAILED_MS)) this._toast(`${this.t("start_failed")}. ${this._startReason(st)}`, true, 8000);
  }
  _position(m) {
    if (this._seekDrag !== null) return this._seekDrag;
    if (this._seekHold && Date.now() < this._seekHold.until) {
      const dt = m.state === "playing" ? (Date.now() - this._seekHold.at) / 1000 : 0;
      return Math.min(m.duration || Infinity, this._seekHold.pos + dt);
    }
    let pos = m.position;
    if (m.state === "playing" && m.updatedAt) {
      const t = Date.parse(m.updatedAt);
      if (!Number.isNaN(t)) pos += Math.max(0, (Date.now() - t) / 1000);
    }
    return m.duration ? Math.min(pos, m.duration) : pos;
  }
  _renderPlayer() {
    const np = this._st("now_playing");
    this._noteFailedStart((np && np.attributes && np.attributes.start) || {}); // before the model: it ends a pending press
    const stale = this._pendingStart && Date.now() - this._pendingStart.at >= this._pendingMs ? this._pendingStart : null;
    if (stale) this._pendingStart = null;
    const m = this._playerModel();
    if (stale && !stale.seen && !m.active && !m.start.phase) this._toast(this.t("start_noanswer"), true, 6000); // nobody answered the press
    const el = this._root.querySelector(".player");
    const sm = m.start;
    const busy = sm.phase === "starting" || sm.phase === "waiting";
    clearTimeout(this._timers.start);
    if (sm.ttl > 0) this._timers.start = setTimeout(() => this._renderPlayer(), sm.ttl + 100); // `waiting` / `failed` end by the clock
    const sig = JSON.stringify([m.state, m.title, m.episode, m.art, m.target, m.canSeek, m.duration, m.resumable, m.inApp, sm.phase, sm.step, sm.slug, sm.title, sm.episode, sm.text, sm.target]);
    if (this._sig.player !== sig) {
      this._sig.player = sig;
      el.classList.toggle("idle", !m.active);
      el.classList.toggle("busy", busy);
      el.classList.toggle("failed", !m.active && sm.phase === "failed");
      const tvchip = () =>
        `<button class="tvchip" data-act="tv-menu" aria-haspopup="menu" aria-label="${esc(this.t("tv"))}">${icon("tv")}${esc(this._targetLabel(m.target || this._targetKey()))}${icon("down", "caret")}</button>`;
      const art = `<button class="pl-art" data-act="player-open" style="--h:${hue(m.slug)}" aria-label="${esc(m.title)}">${imgTag(m.art, "poster", 'loading="eager"')}</button>`;
      if (!m.active && sm.phase) {
        // a start on its way (spinner instead of ▶) or the start that just failed (the reason, ▶ tries again)
        const sArt = `<button class="pl-art" data-act="player-open" style="--h:${hue(sm.slug)}" aria-label="${esc(sm.title)}">${imgTag(sm.art, "poster", 'loading="eager"')}</button>`;
        const inApp = sm.phase === "app";
        const what = busy ? [sm.phase === "waiting" ? this.t("start_wait") : this.t(sm.step === "video" ? "start_video" : "start_tv"), sm.episode].filter(Boolean).join(" · ") : inApp ? [this.t("in_app"), sm.episode].filter(Boolean).join(" · ") : sm.episode;
        const chip = `<button class="tvchip" data-act="tv-menu" aria-haspopup="menu" aria-label="${esc(this.t("tv"))}">${icon("tv")}${esc(this._targetLabel(sm.target || this._targetKey()))}${icon("down", "caret")}</button>`;
        el.innerHTML = `<div class="pl-grid">
          ${busy || inApp ? "" : `<div class="pl-err" role="alert">${esc(`${this.t("start_failed")}. ${sm.text}`)}</div>`}
          <div class="pl-left">
            ${sArt}
            <div class="pl-text" data-act="player-open">
              <div class="pl-title">${esc(sm.title || m.title)}</div>
              <div class="pl-sub" ${busy ? 'role="status" aria-live="polite"' : ""}>${esc(what)}</div>
            </div></div>
          <div class="pl-ctrls">${busy ? `<div class="pl-busy" role="progressbar" aria-label="${esc(this.t("start_wait"))}"></div>` : inApp ? "" : `<button class="icon-btn big" data-act="pl-resume" aria-label="${esc(this.t("continue"))}">${icon("play")}</button>`}${chip}</div>
        </div>`;
      } else if (!m.active) {
        el.innerHTML = `<div class="pl-grid">
          <div class="pl-left">
            ${m.resumable ? art : `<div class="pl-art" style="--h:220">${icon("tv")}</div>`}
            <div class="pl-text" ${m.resumable ? 'data-act="player-open"' : ""}>
              <div class="pl-title">${esc(m.resumable ? m.title : this.t("nothing_playing"))}</div>
              <div class="pl-sub ${m.resumable ? "" : "hint"}">${esc(m.resumable ? `${this.t("continue")}${m.episode ? ` · ${m.episode}` : ""}` : this.t("idle_hint"))}</div>
            </div></div>
          <div class="pl-ctrls">${m.resumable ? `<button class="icon-btn big" data-act="pl-resume" aria-label="${esc(this.t("continue"))}">${icon("play")}</button>` : ""}${tvchip()}</div>
        </div>`;
      } else {
        const playing = m.state === "playing";
        const sub = m.inApp ? [this.t("in_app"), m.episode].filter(Boolean).join(" · ") : m.episode;
        el.innerHTML = `<div class="pl-grid">
            <div class="pl-left">${art}
              <div class="pl-text" data-act="player-open"><div class="pl-title">${esc(m.title)}</div><div class="pl-sub">${esc(sub)}</div></div></div>
            <div class="pl-center">
              ${m.inApp ? "" : `<div class="pl-ctrls">
                <button class="icon-btn" data-act="pl-stop" aria-label="${esc(this.t("stop"))}">${icon("stop")}</button>
                <button class="icon-btn" data-act="pl-prev" aria-label="${esc(this.t("prev"))}">${icon("prev")}</button>
                <button class="icon-btn big" data-act="pl-toggle" aria-label="${esc(playing ? this.t("pause") : this.t("play"))}">${icon(playing ? "pause" : "play")}</button>
                <button class="icon-btn" data-act="pl-next" aria-label="${esc(this.t("next"))}">${icon("next")}</button>
              </div>`}
              <div class="seekrow"><span class="p"></span><div class="seekbox"><input class="seek" type="range" min="0" max="${Math.max(1, Math.round(m.duration))}" step="1" value="0" ${m.canSeek ? "" : "disabled"} aria-label="seek"></div><span class="d"></span></div>
            </div>
            <div class="pl-right">${tvchip()}</div>
          </div>`;
        for (const input of el.querySelectorAll("input.seek")) {
          input.addEventListener("input", () => {
            this._seekDrag = Number(input.value);
            this._tickPlayer();
          });
          input.addEventListener("change", () => {
            const pos = Number(input.value);
            this._seekDrag = null;
            this._seekHold = { pos, at: Date.now(), until: Date.now() + 6000 };
            this._player("media_seek", { seek_position: pos }, this.t("seeking", { t: fmtTime(pos) }));
            this._tickPlayer();
          });
        }
      }
      this._measure();
    }
    this._model = m;
    this._tickPlayer();
  }
  _tickPlayer() {
    const m = this._model;
    if (!m || !m.active) return;
    const el = this._root.querySelector(".player");
    const pos = this._position(m);
    const pct = m.duration ? `${((pos / m.duration) * 100).toFixed(2)}%` : "0%";
    for (const input of el.querySelectorAll("input.seek")) {
      if (this._seekDrag === null || this._root.activeElement !== input) input.value = String(Math.round(pos));
      input.style.setProperty("--pct", pct);
    }
    const p = el.querySelector(".seekrow .p");
    if (p) p.textContent = m.duration ? fmtTime(pos) : "";
    const d = el.querySelector(".seekrow .d");
    if (d) d.textContent = m.duration ? fmtTime(m.duration) : "";
  }

  // ------------------------------------------------------------------------------------------------ TV menu
  _openTvMenu(anchor) {
    this._closePop();
    const app = this._root.querySelector(".app");
    const r = anchor.getBoundingClientRect();
    const a = app.getBoundingClientRect();
    const cur = this._targetKey();
    const cover = document.createElement("div");
    cover.className = "pop-cover";
    cover.addEventListener("click", () => this._closePop());
    const pop = document.createElement("div");
    pop.className = "pop";
    pop.setAttribute("role", "menu");
    pop.innerHTML = this._targets()
      .map((tv) => `<button role="menuitemradio" aria-checked="${tv.key === cur}" data-act="tv-pick" data-tv="${tv.key}">${icon("tv")}${esc(tv.label)}${tv.key === cur ? `<span class="ck">${icon("check")}</span>` : ""}</button>`)
      .join("");
    app.append(cover, pop);
    const w = 220;
    const left = Math.min(Math.max(8, r.right - a.left - w), a.width - w - 8);
    pop.style.left = `${left}px`;
    pop.style.width = `${w}px`;
    pop.style.bottom = `${a.bottom - r.top + 8}px`;
    this._pop = [cover, pop];
  }
  _closePop() {
    if (!this._pop) return;
    for (const n of this._pop) n.remove();
    this._pop = null;
  }
  _pickTv(key) {
    this._closePop();
    const tv = this._targets().find((x) => x.key === key);
    if (!tv) return;
    const m = this._playerModel();
    if (this.E.default_tv) this._call("select", "select_option", { entity_id: this.E.default_tv, option: tv.option }, null, true);
    if (m.active && m.target !== key) this._svc("switch_target", { target: key }, this.t("moving", { tv: tv.label }));
    else this._toast(this.t("tv_default", { tv: tv.label }));
  }

  // ------------------------------------------------------------------------------------------------ details sheet
  _syncSheetWithUrl() {
    const slug = new URLSearchParams(location.search).get("anime") || "";
    if (slug && (!this._sheet || this._sheet.slug !== slug)) {
      // a deep link or the browser's forward button: open what the URL says
      this._sheet = { slug, path: "", item: null, descOpen: false, epsOpen: false, season: null, shown: false };
      this._requestDetails(slug, "");
    } else if (!slug && this._sheet && this._sheet.urlPushed) {
      this._dropSheet(); // the back button closed it
    }
  }
  _openDetails(item, path) {
    const slug = item.slug;
    if (!slug) return;
    this._sheet = { slug, path: path || "", item, descOpen: false, epsOpen: false, season: null, shown: false, urlPushed: true };
    const url = new URL(location.href);
    url.searchParams.set("anime", slug);
    history.pushState({ jutsuSheet: slug }, "", `${url.pathname}${url.search}`);
    this._requestDetails(slug, path || "");
    this._schedule();
  }
  _requestDetails(slug, path) {
    this._svc("select_anime", { slug, episode_path: path || "" }, null, true);
  }
  _closeDetails() {
    if (!this._sheet) return;
    if (this._sheet.urlPushed && history.state && history.state.jutsuSheet) history.back();
    else {
      const url = new URL(location.href);
      url.searchParams.delete("anime");
      history.replaceState(null, "", `${url.pathname}${url.search}`);
      this._dropSheet();
    }
  }
  _dropSheet() {
    if (!this._sheet) return;
    this._sheet = null;
    this._svc("select_anime", { slug: "" }, null, true);
    this._schedule();
  }
  _sheetData() {
    const s = this._sheet;
    const sel = this._st("selected_anime");
    const loaded = sel && sel.state === s.slug;
    const a = loaded ? sel.attributes : {};
    const base = s.item || {};
    return { loaded, d: { ...base, ...a, slug: s.slug, title: a.title || base.title || "", following: this._following({ ...base, ...a }) } };
  }
  _renderSheet() {
    const layer = this._root.querySelector(".sheet-layer");
    const app = this._root.querySelector(".app");
    if (!this._sheet) {
      if (layer.firstChild) {
        const sheet = layer.querySelector(".sheet");
        const bd = layer.querySelector(".backdrop");
        if (sheet) sheet.classList.remove("show");
        if (bd) bd.classList.remove("show");
        const old = [...layer.children];
        setTimeout(() => old.forEach((n) => n.remove()), 260);
        this._sig.sheet = null;
      }
      app.classList.remove("locked");
      return;
    }
    app.classList.add("locked");
    const s = this._sheet;
    const { loaded, d } = this._sheetData();
    const sig = JSON.stringify([s.slug, s.descOpen, s.epsOpen, s.season, loaded, d, this._targetKey()]);
    let sheet = layer.querySelector(".sheet:not(.leaving)");
    if (!sheet || layer.querySelector(".sheet").dataset.slug !== s.slug) {
      layer.innerHTML = `<div class="backdrop" data-act="sheet-close"></div><div class="sheet" role="dialog" aria-modal="true" data-slug="${esc(s.slug)}"></div>`;
      sheet = layer.querySelector(".sheet");
      requestAnimationFrame(() => {
        layer.querySelector(".backdrop").classList.add("show");
        sheet.classList.add("show");
      });
      this._sig.sheet = null;
    }
    if (this._sig.sheet === sig) return;
    this._sig.sheet = sig;
    const top = sheet.scrollTop;
    sheet.innerHTML = this._sheetHtml(s, loaded, d);
    sheet.scrollTop = top;
  }
  _sheetHtml(s, loaded, d) {
    const title = d.title || s.slug;
    const orig = d.title_orig && d.title_orig !== title ? d.title_orig : d.title_en && d.title_en !== title ? d.title_en : "";
    const facts = [];
    if (d.rating) facts.push(`<span class="star">${icon("star")}${Number(d.rating).toFixed(1)}</span>`);
    if (d.year) facts.push(`<span>${esc(d.year)}</span>`);
    if (d.episodes_count) facts.push(`<span>${esc(d.episodes_count)} ${esc(this._epWord(d.episodes_count))}</span>`);
    if (d.status === "ongoing") facts.push(`<span class="ongoing">${esc(this.t("status_ongoing"))}</span>`);
    else if (d.status === "finished") facts.push(`<span>${esc(this.t("status_finished"))}</span>`);
    if (d.age_rating) facts.push(`<span>${esc(d.age_rating)}</span>`);
    const factsHtml = facts.join('<span class="sep">·</span>');
    const resume = d.resume || null;
    const contLabel = resume && resume.episode_label ? `${this.t("continue")} · ${resume.episode_label}` : resume ? this.t("continue") : this.t("watch");
    const count = Number(d.count || 0);
    const watched = Number(d.watched || 0);
    const progress = loaded && count ? `${this.t("watched_of", { w: watched, n: count })}${d.current && d.current.episode_label ? ` · ${this.t("now_ep", { e: d.current.episode_label })}` : ""}` : "";
    const genres = (d.genres || []).map((g) => `<span>${esc(g)}</span>`).join("");
    const desc = d.description || "";
    const seasons = Array.isArray(d.seasons) ? d.seasons : [];
    // AniList has no banner for some titles, and a jut.su-only title never has one: the service then sends the
    // cover as the banner. A portrait cover cropped to a strip is a blown-up mess, so the hero shows it blurred
    // and enlarged instead — the poster's own colours, no picture made up.
    const realBanner = !!d.banner_https && d.banner_https !== d.poster_https;
    const hero = `<div class="hero ${realBanner ? "" : "ambient"}" style="--h:${hue(s.slug)}">${imgTag(d, realBanner ? "banner" : "poster", 'loading="eager"')}</div>`;
    const head = `<div class="d-head"><div class="d-poster" style="--h:${hue(s.slug)}">${imgTag(d, "poster", 'loading="eager"')}</div>
      <div class="d-titles"><h2>${esc(title)}</h2>${orig ? `<div class="orig">${esc(orig)}</div>` : ""}
      ${loaded ? `<div class="d-facts">${factsHtml}</div>` : `<div class="d-skel shimmer" style="width:180px"></div>`}</div></div>`;
    let body;
    if (loaded && d.error) {
      // the service could not read the anime page: say so; a tile's episode can still be played
      body = `<div class="d-body"><div class="d-progress d-error" role="alert">${esc(d.error)}</div>
        ${s.path ? `<div class="d-actions"><button class="btn primary" data-act="d-continue">${icon("play")}${esc(this.t("continue"))}</button></div>` : ""}</div>`;
    } else if (!loaded) {
      body = `<div class="d-body"><div class="d-progress">${esc(this.t("loading_card"))}</div>
        <div class="d-actions"><button class="btn primary" data-act="d-continue">${icon("play")}${esc(this.t("continue"))}</button></div>
        <div class="d-skel shimmer" style="width:92%"></div><div class="d-skel shimmer" style="width:85%"></div><div class="d-skel shimmer" style="width:60%"></div></div>`;
    } else {
      const fav = !!d.following;
      body = `<div class="d-body">
        ${progress ? `<div class="d-progress">${esc(progress)}</div>` : ""}
        <div class="d-actions">
          <button class="btn primary" data-act="d-continue">${icon("play")}${esc(contLabel)}</button>
          <button class="btn" data-act="d-start">${icon("restart")}${esc(this.t("from_start"))}</button>
          ${seasons.length ? `<button class="btn ${s.epsOpen ? "on" : ""}" data-act="d-eps">${icon("list")}${esc(this.t("episodes"))}${count ? ` · ${watched}/${count}` : ""}</button>` : ""}
          <button class="btn ${fav ? "on" : ""}" data-act="d-follow">${icon(fav ? "bellOn" : "bell")}${esc(fav ? this.t("unfollow") : this.t("follow"))}</button>
        </div>
        ${genres ? `<div class="d-genres">${genres}</div>` : ""}
        ${desc ? `<div class="d-desc ${s.descOpen ? "" : "clamp"}" ${d.description_lang && d.description_lang !== "ru" ? `lang="${esc(d.description_lang)}"` : ""}>${esc(desc)}</div>
          ${desc.length > 260 ? `<button class="d-more" data-act="d-desc">${esc(s.descOpen ? this.t("less") : this.t("more"))}</button>` : ""}` : ""}
        ${s.epsOpen ? this._seasonsHtml(s, seasons) : ""}
      </div>`;
    }
    return `<div class="sheet-top"><button class="icon-btn x" data-act="sheet-close" aria-label="${esc(this.t("close"))}">${icon("close")}</button></div><div class="grab"></div>${hero}${head}${body}`;
  }
  _epWord(n) {
    if (this.L === STRINGS.en) return n === 1 ? "episode" : "episodes";
    return pluralRu(n, this.t("ep_one"), this.t("ep_few"), this.t("ep_many"));
  }
  _seasonsHtml(s, seasons) {
    const current = seasons.findIndex((g) => (g.episodes || []).some((e) => e.current));
    const openIdx = s.season !== null ? s.season : current >= 0 ? current : 0;
    return `<div class="seasons">${seasons
      .map((g, gi) => {
        const eps = g.episodes || [];
        const w = eps.filter((e) => e.watched).length;
        const open = gi === openIdx;
        const chips = open
          ? `<div class="eps">${eps
              .map((e) => {
                const film = !!e.label;
                const cls = e.current ? "c" : e.watched ? "w" : "";
                const lab = esc(e.label || e.number);
                const ic = e.watched ? icon("check") : e.current ? icon("play") : "";
                const pr = !e.watched && e.progress_pct ? `<span class="pr" style="width:${clampPct(e.progress_pct)}%"></span>` : "";
                return `<button class="ep ${cls} ${film ? "film" : ""}" data-act="d-ep" data-id="${esc(e.id)}" data-label="${lab}">${ic}${lab}${pr}</button>`;
              })
              .join("")}</div>`
          : "";
        return `<div class="season ${open ? "open" : ""}"><button data-act="d-season" data-i="${gi}"><span class="lbl">${esc(g.label)}</span><span class="cnt">${w}/${eps.length}</span>${icon("down")}</button>${chips}</div>`;
      })
      .join("")}</div>`;
  }

  // ------------------------------------------------------------------------------------------------ actions
  /**
   * `hass.callService` with a toast: `okText` on success, the error otherwise (`quiet` only skips the success one).
   * HA's own error toast is off (`notifyOnError` = false): one message, the panel's.
   */
  async _call(domain, service, data, okText = null, quiet = false) {
    if (!this._hass) return false;
    try {
      await this._hass.callService(domain, service, data, undefined, false);
      if (okText && !quiet) this._toast(okText);
      return true;
    } catch (e) {
      this._toast(this.t("failed", { e: (e && (e.message || e.code)) || String(e) }), true);
      return false;
    }
  }
  /**
   * One of the integration's `jutsu_tv.*` services, for this config entry. Called without `return_response`, so HA
   * answers at once and the work runs in the background: a start that waits for a TV would otherwise fail with HA's
   * «connection lost» when the phone app is put aside for a moment. What became of a start is told by the now-playing
   * sensor (`_startModel`).
   */
  _svc(service, data = {}, okText = null, quiet = false) {
    return this._call("jutsu_tv", service, { config_entry_id: this._cfg.entry_id, ...data }, okText, quiet);
  }
  /** A standard media_player service on the integration's player entity. */
  _player(service, data = {}, okText = null, quiet = false) {
    if (!this.E.player) return Promise.resolve(false);
    return this._call("media_player", service, { entity_id: this.E.player, ...data }, okText, quiet);
  }
  /** A press of one of the integration's button entities. */
  _button(key, okText = null) {
    if (!this.E[key]) return Promise.resolve(false);
    return this._call("button", "press", { entity_id: this.E[key] }, okText);
  }
  /** Toggle one of the integration's switch entities. */
  _toggle(key) {
    if (!this.E[key]) return Promise.resolve(false);
    return this._call("switch", "toggle", { entity_id: this.E[key] });
  }
  _toast(text, err = false, ms = 0) {
    const el = this._root.querySelector(".toast");
    el.textContent = text;
    el.classList.toggle("err", !!err);
    el.classList.add("show");
    clearTimeout(this._timers.toast);
    this._timers.toast = setTimeout(() => el.classList.remove("show"), ms || (err ? 4500 : 2400));
  }
  /**
   * A play press. While a start is on its way, a second press for the same thing on the same TV (`kind` "resume":
   * the same anime; "episode": the same episode) is refused with a toast: every extra press would queue one more
   * start behind the first (six presses, six queued starts). Otherwise the bar shows the start at once.
   * Returns the pending record, or null when the press was refused.
   */
  _beginStart(kind, info) {
    const cur = this._playerModel().start;
    const target = this._targetKey();
    if (cur.phase === "starting" || cur.phase === "waiting") {
      const sameTv = !cur.target || !target || cur.target === target;
      const same = kind === "episode" ? !!info.episodeId && !!cur.episodeId && Number(info.episodeId) === Number(cur.episodeId) : !info.slug || !cur.slug || info.slug === cur.slug;
      if (same && sameTv) {
        this._toast(this.t("start_busy", { t: cur.title || info.title || "" }));
        return null;
      }
    }
    const np = this._st("now_playing");
    const raw = (np && np.attributes && np.attributes.start) || {};
    const appAt = raw.phase === "app" ? raw.at || "" : ""; // an app start already shown: only a newer one answers this press
    const pend = { at: Date.now(), target, slug: "", title: "", episode: "", episodeId: null, art: {}, ...info, seen: false, appAt, wasActive: this._playerModel().active };
    this._pendingStart = pend;
    this._renderPlayer();
    return pend;
  }
  /** Hand a start to HA; when HA refuses the call itself (the error is toasted) the press is over. */
  async _startCall(pend, service, data) {
    if (await this._svc(service, data, null, true)) return;
    if (this._pendingStart === pend) this._pendingStart = null;
    this._renderPlayer();
  }
  _play(data, title, kind = "resume", info = {}) {
    if (!this._hass) return;
    const pend = this._beginStart(kind, { slug: data.anime || "", title, ...info });
    if (!pend) return;
    const tv = pend.target ? this._targetLabel(pend.target) : "";
    this._toast(tv ? this.t("starting_on", { t: title, tv }) : this.t("starting", { t: title }));
    this._startCall(pend, "play", { ...data, ...(pend.target ? { target: pend.target } : {}) });
  }
  _playItem(item) {
    const data = item.path ? { episode_path: item.path } : { anime: item.slug };
    this._play(data, item.title || item.slug, "resume", { slug: item.slug, art: item });
  }
  _tileTap(tile) {
    const entry = this._tiles.get(tile.dataset.key);
    if (!entry) return;
    this._openDetails(entry.item, entry.item.path || "");
  }

  _onClick(e) {
    const el = e.target.closest("[data-act]");
    if (!el) {
      const tile = e.target.closest(".tile");
      if (tile && !tile.classList.contains("skeleton")) {
        if (this._longFired) {
          this._longFired = false;
          return;
        }
        this._tileTap(tile);
      }
      return;
    }
    const act = el.dataset.act;
    const sheet = this._sheet;
    switch (act) {
      case "menu":
        this.dispatchEvent(new Event("hass-toggle-menu", { bubbles: true, composed: true }));
        break;
      case "tab": {
        const tab = el.dataset.tab;
        if (tab === this._tab()) this._root.querySelector(".scroller").scrollTo({ top: 0, behavior: "smooth" });
        else this._navigate(`${this._base()}/${tab}`);
        break;
      }
      case "search-open":
        this._searchOpen = true;
        this._renderHeader();
        this._root.querySelector(".search input").focus();
        break;
      case "search-x": {
        // ✕ clears the text; on a phone a second ✕ (or ✕ on an empty field) folds the field back into the 🔍 button
        const input = this._root.querySelector(".search input");
        const hadText = !!this._q;
        input.value = "";
        this._q = "";
        if (!hadText) this._searchOpen = false;
        else if (!this._wide) this._searchOpen = true;
        this._commitSearch(true);
        this._renderHeader();
        if (hadText) input.focus();
        break;
      }
      case "tile-play": {
        e.stopPropagation();
        const entry = this._tiles.get(el.dataset.key);
        if (entry) this._playItem(entry.item);
        break;
      }
      case "library-toggle":
        this._libraryOpen = !this._libraryOpen;
        this._save("libraryOpen", this._libraryOpen);
        this._schedule();
        break;
      case "row-expand": {
        const r = el.dataset.row;
        if (this._expanded.has(r)) this._expanded.delete(r);
        else this._expanded.add(r);
        this._schedule();
        break;
      }
      case "cat": {
        const kind = el.dataset.kind;
        const next = toggleQuery(this._catalogText(), kind, el.dataset.key || "");
        if (kind === "page") this._root.querySelector(".scroller").scrollTo({ top: 0, behavior: "smooth" });
        if (next !== this._catalogText()) this._setCatalog(next);
        break;
      }
      case "tv-set":
      case "tv-pick":
        this._pickTv(el.dataset.tv);
        break;
      case "tv-menu":
        e.stopPropagation();
        this._openTvMenu(el);
        break;
      case "autoplay":
        this._toggle("autoplay");
        break;
      case "skip-opening":
        this._toggle("skip_opening");
        break;
      case "skip-ending":
        this._toggle("skip_ending");
        break;
      case "quality":
        this._svc("set_quality", { quality: Number(el.dataset.q) }, `${el.dataset.q}p`);
        break;
      case "relogin":
        this._button("relogin", this.t("set_relogin_started"));
        break;
      case "sync":
        this._button("sync_library", this.t("set_sync_started"));
        break;
      case "pl-toggle": {
        const m = this._playerModel();
        if (m.state === "playing") this._player("media_pause");
        else this._svc("continue", this._targetKey() ? { target: this._targetKey() } : {});
        break;
      }
      case "pl-resume": {
        // ▶ of the idle bar starts exactly what the bar shows: after a failed start that episode again, else the
        // current episode of the anime under «Продолжить» (the service's own "last anime" can be another one)
        const m = this._playerModel();
        const f = m.start.phase === "failed" ? m.start : null;
        const slug = f ? f.slug : m.slug;
        if (!slug) {
          this._svc("continue", this._targetKey() ? { target: this._targetKey() } : {});
          break;
        }
        const data = f && f.episodeId ? { episode_id: Number(f.episodeId) } : { anime: slug };
        this._play(data, f ? f.title : m.title, f && f.episodeId ? "episode" : "resume", f ? { slug, episode: f.episode, episodeId: f.episodeId, art: f.art } : { slug, episode: m.episode, art: m.art });
        break;
      }
      case "pl-next":
        this._player("media_next_track");
        break;
      case "pl-prev":
        this._player("media_previous_track");
        break;
      case "pl-stop":
        this._player("media_stop");
        break;
      case "player-open": {
        const m = this._playerModel();
        const sm = m.start.phase && m.start.slug ? m.start : null; // the bar shows a start: open that anime
        if (sm) this._openDetails({ slug: sm.slug, title: sm.title, poster: sm.art.poster, poster_https: sm.art.poster_https }, "");
        else if (m.slug) this._openDetails({ slug: m.slug, title: m.title, poster: m.art.poster, poster_https: m.art.poster_https }, "");
        break;
      }
      case "sheet-close":
        this._closeDetails();
        break;
      case "d-continue": {
        if (!sheet) break;
        const { d } = this._sheetData();
        const r = d.resume || null;
        const data = r && r.episode_path ? { episode_path: r.episode_path } : r && r.episode_id ? { episode_id: r.episode_id } : sheet.path ? { episode_path: sheet.path } : { anime: sheet.slug };
        this._play(data, d.title || sheet.slug, "resume", { slug: sheet.slug, episode: (r && r.episode_label) || "", art: d });
        break;
      }
      case "d-start": {
        if (!sheet) break;
        const { d } = this._sheetData();
        const data = d.first_episode_id ? { episode_id: d.first_episode_id, from_start: true } : { anime: sheet.slug, episode: 1 };
        this._play(data, d.title || sheet.slug, "episode", { slug: sheet.slug, episodeId: d.first_episode_id || null, art: d });
        break;
      }
      case "d-eps":
        if (sheet) {
          sheet.epsOpen = !sheet.epsOpen;
          this._schedule();
        }
        break;
      case "d-season":
        if (sheet) {
          const i = Number(el.dataset.i);
          const { d } = this._sheetData();
          const seasons = d.seasons || [];
          const current = seasons.findIndex((g) => (g.episodes || []).some((x) => x.current));
          const openIdx = sheet.season !== null ? sheet.season : current >= 0 ? current : 0;
          sheet.season = openIdx === i ? -1 : i;
          this._schedule();
        }
        break;
      case "d-desc":
        if (sheet) {
          sheet.descOpen = !sheet.descOpen;
          this._schedule();
        }
        break;
      case "d-ep": {
        if (!sheet) break;
        const { d } = this._sheetData();
        this._play({ episode_id: Number(el.dataset.id) }, `${d.title || sheet.slug} · ${el.dataset.label}`, "episode", { slug: sheet.slug, title: d.title || sheet.slug, episode: el.dataset.label || "", episodeId: Number(el.dataset.id), art: d });
        break;
      }
      case "d-follow": {
        if (!sheet) break;
        const { d } = this._sheetData();
        const value = !d.following;
        this._follow.set(sheet.slug, { value, at: Date.now() });
        this._svc(value ? "follow" : "unfollow", { anime: sheet.slug }, this.t(value ? "followed" : "unfollowed", { t: d.title || sheet.slug }));
        this._schedule();
        break;
      }
      default:
        break;
    }
  }

  // long press on a tile = play at once
  _onPointerDown(e) {
    const tile = e.target.closest && e.target.closest(".tile");
    if (!tile || tile.classList.contains("skeleton") || e.target.closest("[data-act]") || e.button > 0) return;
    this._cancelPress();
    this._longFired = false;
    this._press = { tile, x: e.clientX, y: e.clientY };
    tile.classList.add("pressing");
    this._press.timer = setTimeout(() => {
      const entry = this._tiles.get(tile.dataset.key);
      tile.classList.remove("pressing");
      if (!entry) return;
      this._longFired = true;
      if (navigator.vibrate) navigator.vibrate(15);
      this._playItem(entry.item);
      setTimeout(() => (this._longFired = false), 800);
    }, LONG_PRESS_MS);
  }
  _onPointerMove(e) {
    if (!this._press) return;
    if (Math.abs(e.clientX - this._press.x) > 10 || Math.abs(e.clientY - this._press.y) > 10) this._cancelPress();
  }
  _cancelPress() {
    if (!this._press) return;
    clearTimeout(this._press.timer);
    this._press.tile.classList.remove("pressing");
    this._press = null;
  }

  _onImgError(e) {
    const img = e.target;
    if (!(img instanceof HTMLImageElement)) return;
    const fb = img.dataset.fallback;
    if (fb && img.src !== fb) {
      img.removeAttribute("data-fallback");
      img.src = fb;
    } else img.classList.add("broken");
  }
}

if (!customElements.get(TAG)) customElements.define(TAG, JutsuAnimePanel);

export { JutsuAnimePanel, parseQuery, canonicalQuery, toggleQuery, PANEL_VERSION };
