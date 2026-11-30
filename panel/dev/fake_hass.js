// A fake Home Assistant `hass` for the panel's dev page (panel/dev/index.html) and its Playwright checks.
// The states mirror what the integration's entities carry, built from panel/dev/fake_data.js (jut.su fixtures +
// AniList artwork). `callService` answers the way the `jutsu_tv.*` services and the entities' standard services do,
// with small delays, and hands the panel a fresh `hass` (like HA does on every state change).
import DATA from "./fake_data.js";

const T = Object.fromEntries(DATA.titles.map((t) => [t.slug, t]));
const pick = (...slugs) => slugs.map((s) => T[s]).filter(Boolean);
const card = (t) => ({
  slug: t.slug,
  title: t.title,
  title_en: t.title_en,
  poster: t.poster,
  banner: t.banner,
  poster_https: t.poster_https,
  banner_https: t.banner_https,
  rating: t.rating,
  genres: t.genres,
});
const blurb = (t) => [t.year, t.episodes ? `${t.episodes} серий` : "", t.ongoing ? "онгоинг" : ""].filter(Boolean).join(" · ");
const now = () => new Date().toISOString();
const ago = (min) => new Date(Date.now() - min * 60000).toISOString();

const FOLLOWING = new Set(["oneepiece", "jujutsu-kaisen", "kime-no-yaiba"]);

function libraryItem(t, watched, current) {
  const count = t.episodes || 12;
  return {
    ...card(t),
    seasons: [{ label: "Серии", count, watched: Math.min(watched, count) }],
    current: current ? { episode_label: current.label, progress_pct: current.pct } : null,
    watching: !!current,
    following: FOLLOWING.has(t.slug),
    last_watched_at: current ? ago(60) : null,
  };
}

function buildLibrary() {
  const items = [
    libraryItem(T.oneepiece, 1176, { label: "1177 серия", pct: 42 }),
    libraryItem(T["shingekii-no-kyojin"], 61, { label: "3 сезон, 1 серия", pct: 0 }),
    libraryItem(T["jujutsu-kaisen"], 30, { label: "31 серия", pct: 12 }),
    libraryItem(T["kime-no-yaiba"], 26, { label: "27 серия", pct: 0 }),
    libraryItem(T["stein-gate"], 49, null),
    libraryItem(T["cowboy-bebop"], 26, null),
    libraryItem(T["mob-100"], 14, { label: "15 серия", pct: 63 }),
    libraryItem(T["boku-dake"], 12, null),
    libraryItem(T["hunter-hunter"], 75, { label: "76 серия", pct: 5 }),
    libraryItem(T.toradora, 25, null),
    libraryItem(T["neon-evangelion"], 8, { label: "9 серия", pct: 0 }),
    libraryItem(T["haaikyu"], 40, { label: "41 серия", pct: 0 }),
  ];
  const queue = [
    [T.oneepiece, "1177 серия", 42, "oneepiece/episode-1177.html"],
    [T["mob-100"], "15 серия (2 сезон)", 63, "mob-100/season-2/episode-3.html"],
    [T["jujutsu-kaisen"], "7 серия (2 сезон)", 12, "jujutsu-kaisen/season-2/episode-7.html"],
    [T["shingekii-no-kyojin"], "1 серия (3 сезон)", 0, "shingekii-no-kyojin/season-3/episode-1.html"],
    [T["hunter-hunter"], "76 серия", 5, "hunter-hunter/episode-76.html"],
    [T["kime-no-yaiba"], "4 серия (3 сезон)", 0, "kime-no-yaiba/season-3/episode-4.html"],
    [T["neon-evangelion"], "9 серия", 0, "neon-evangelion/episode-9.html"],
    [T.haaikyu, "16 серия (3 сезон)", 0, "haaikyu/season-3/episode-16.html"],
  ].map(([t, label, pct, path]) => ({
    ...card(t),
    seasons: [],
    current: { episode_label: label, progress_pct: pct },
    watching: true,
    following: FOLLOWING.has(t.slug),
    last_watched_at: null,
    episode_label: label,
    episode_path: path,
    progress_pct: pct,
    watched: false,
    source: "queue",
  }));
  const recommendations = pick("re-zerou-kara", "yakusoku-neverland", "code-geass", "life-no-game", "noragamii", "angela-beats", "mirai-nikki").map(
    (t) => ({ ...card(t), blurb: blurb(t), following: false }),
  );
  const new_episodes = [
    [T.oneepiece, "1178 серия"],
    [T.bleeach, "Тысячелетняя кровавая война, 27 серия"],
    [T["boku-hero-academia"], "8 сезон, 9 серия"],
    [T["kono-subarashii"], "3 сезон, 11 серия"],
  ].map(([t, label]) => ({ ...card(t), episode_label: label, episode_path: `${t.slug}/episode-x.html`, preview: t.banner_https }));
  return { items, queue, recommendations, new_episodes };
}

const WHY = {
  "stein-gate": "Путешествия во времени и мощный финал — одна из самых высоких оценок на AniList.",
  "boku-dake": "Короткий триллер на 12 серий: детектив с перемотками во времени.",
  "yakusoku-neverland": "Напряжённый побег из «идеального» приюта, психологический триллер.",
  "re-zerou-kara": "Исекай с петлёй смертей и драмой — то, что ты просил.",
  "cowboy-bebop": "Классика: космос, джаз и охотники за головами.",
  "mob-100": "Комедия и экшен от автора «Ванпанчмена», очень стильная анимация.",
  "life-no-game": "Лёгкий исекай про гениев-геймеров в мире, где всё решают игры.",
  haaikyu: "Спортивное аниме, которое заряжает: волейбол и командный дух.",
  "angela-beats": "Короткая история о загробной школе: смешно и трогательно.",
};

function buildRecs(query) {
  const q = (query || "").toLowerCase();
  let list = Object.keys(WHY).map((s) => T[s]);
  if (q.includes("исекай")) list = pick("re-zerou-kara", "life-no-game", "kono-subarashii", "sword-arts-online", "noragamii");
  if (q.includes("короткое") || q.includes("корот")) list = pick("boku-dake", "life-no-game", "angela-beats", "yakusoku-neverland");
  return {
    query: query || "что посмотреть",
    updated_at: now(),
    items: list.map((t) => ({ ...card(t), year: t.year, episodes: t.episodes, why: WHY[t.slug] || `Жанры: ${t.genres.join(", ")}`, blurb: WHY[t.slug] || "", following: false })),
  };
}

function seasonsFor(t) {
  const n = Math.min(t.episodes || 12, 400);
  const per = n > 100 ? 50 : n > 30 ? 25 : n;
  const out = [];
  let id = 5000;
  for (let start = 1, k = 1; start <= n; start += per, k++) {
    const eps = [];
    for (let e = start; e < Math.min(start + per, n + 1); e++) eps.push({ id: id++, number: e });
    out.push({ key: `s${k}`, label: n > per ? `${k} сезон` : "Серии", episodes: eps });
  }
  return out;
}

function selectedPayload(slug, path, lib) {
  const t = T[slug] || { slug, title: slug, genres: [] };
  const item = lib.items.find((x) => x.slug === slug);
  const real = DATA.details[slug];
  let seasons = real ? JSON.parse(JSON.stringify(real.seasons)) : seasonsFor(t);
  const watchedTo = item ? item.seasons[0].watched : 0;
  let count = 0;
  let current = null;
  let n = 0;
  for (const g of seasons) {
    for (const e of g.episodes) {
      if (e.label) continue;
      n++;
      count++;
      if (n <= watchedTo) e.watched = true;
      else if (n === watchedTo + 1 && item && item.current) {
        e.current = true;
        if (item.current.progress_pct) e.progress_pct = item.current.progress_pct;
        current = { episode_id: e.id, episode_label: item.current.episode_label, progress_pct: item.current.progress_pct };
      }
    }
  }
  const status = real ? real.status : t.ongoing ? "ongoing" : "finished";
  const rating = t.rating;
  const genres = real ? real.genres : t.genres;
  const facts = [rating ? `★ ${rating.toFixed(1)}` : "", real ? real.year : t.year, `${real ? real.episodes_count : t.episodes} серий`, status === "ongoing" ? "Онгоинг" : "Завершён"]
    .filter(Boolean)
    .join(" · ");
  const queued = lib.queue.find((q) => q.slug === slug);
  const resume = path && queued ? { episode_path: path, episode_label: queued.episode_label } : current ? { episode_id: current.episode_id, episode_label: current.episode_label } : null;
  return {
    state: slug,
    attributes: {
      ...card(t),
      slug,
      title_orig: real ? real.title_orig : t.title_orig,
      following: FOLLOWING.has(slug),
      count,
      watched: Math.min(watchedTo, count),
      year: real ? real.year : t.year,
      episodes_count: real ? real.episodes_count : t.episodes,
      status,
      genres,
      age_rating: real ? real.age_rating : "16+",
      facts,
      description: real ? real.description : t.description_en,
      description_lang: real ? "ru" : "en",
      first_episode_id: seasons[0] && seasons[0].episodes[0] ? seasons[0].episodes[0].id : null,
      resume,
      current,
      seasons,
    },
  };
}

export const ENTRY_ID = "fake-entry";
export const TARGETS = [
  { key: "living_room", name: "Гостиная" },
  { key: "bedroom", name: "Спальня" },
];
export const ENTITIES = {
  now_playing: "sensor.jutsu_tv_now_playing",
  library: "sensor.jutsu_tv_library",
  recent: "sensor.jutsu_tv_recent",
  recommendations: "sensor.jutsu_tv_recommendations",
  selected_anime: "sensor.jutsu_tv_selected_anime",
  search_results: "sensor.jutsu_tv_search_results",
  catalog_results: "sensor.jutsu_tv_catalog_results",
  catalog_filters: "sensor.jutsu_tv_catalog_filters",
  login: "binary_sensor.jutsu_tv_sign_in",
  player: "media_player.jutsu_tv",
  autoplay: "switch.jutsu_tv_autoplay",
  skip_opening: "switch.jutsu_tv_skip_openings",
  skip_ending: "switch.jutsu_tv_skip_endings",
  default_tv: "select.jutsu_tv_default_tv",
  relogin: "button.jutsu_tv_refresh_sign_in",
  sync_library: "button.jutsu_tv_sync_library",
};

/** The `config` the integration hands the panel (`panel_custom`). */
export function panelConfig(lang = "ru") {
  return { entry_id: ENTRY_ID, lang, version: "0.1.0", entities: { ...ENTITIES }, targets: TARGETS.map((x) => ({ ...x })), default_target: TARGETS[0].key };
}

// `start: "tv_off"`: a play behaves like a TV Home Assistant cannot see: the sensor says `starting`, then `failed`
// with the reason; `start: "app"`: the TV opens the episode in its Jutsu app (`starting`, then `app`, which the
// service clears when the app leaves the screen; then it plays, as the app reports). `login: "off"`: the jut.su session is signed out. `"refused"`: the service refuses the request at once (site down); `"silent"`: nothing answers.
export function createFakeHass({ onChange, playing = "playing", delay = 1, start = "", login = "on" } = {}) {
  const lib = buildLibrary();
  const states = {};
  const set = (id, state, attributes = {}) => {
    states[id] = { entity_id: id, state: String(state), attributes, last_changed: now(), last_updated: now() };
  };
  const E = ENTITIES;
  set(E.library, lib.items.length, lib);
  set(E.recent, 6, {
    items: [
      [T.oneepiece, "1176 серия", 100],
      [T["mob-100"], "2 сезон, 3 серия", 63],
      [T["jujutsu-kaisen"], "2 сезон, 7 серия", 12],
      [T["stein-gate"], "24 серия", 100],
      [T["cowboy-bebop"], "26 серия", 100],
      [T["hunter-hunter"], "76 серия", 5],
    ].map(([t, label, pct], i) => ({ slug: t.slug, title: t.title, poster: t.poster, poster_https: t.poster_https, rating: t.rating, episode_label: label, progress_pct: pct, watched_at: ago(i * 300) })),
  });
  set(E.recommendations, 9, buildRecs(""));
  set(E.search_results, 0, { query: "", items: [] });
  set(E.catalog_filters, 39, DATA.filters);
  set(E.catalog_results, 0, { query: "", page: 1, has_next: false, items: [] });
  set(E.selected_anime, "", {});
  set(E.default_tv, TARGETS[0].name, { options: TARGETS.map((x) => x.name) });
  set(E.autoplay, "on");
  set(E.skip_opening, "off");
  set(E.skip_ending, "off");
  set(E.login, login);

  const op = T.oneepiece;
  const np = {
    state: "playing",
    slug: op.slug,
    anime: op.title,
    title: op.title,
    episode_label: "1177 серия",
    poster: op.poster,
    banner: op.banner,
    poster_https: op.poster_https,
    banner_https: op.banner_https,
    target: TARGETS[0].key,
    player: "dlna",
    quality: 1080,
    position_s: 724,
    duration_s: 1420,
    position_updated_at: now(),
  };
  const setPlaying = (state) => {
    if (state === "idle") {
      set(E.now_playing, "idle", { ...np, state: "idle" });
      set(E.player, "idle", { supported_features: 0, media_title: np.anime, entity_picture: np.banner_https });
    } else if (state === "off") {
      set(E.now_playing, "idle", {});
      set(E.player, "off", { supported_features: 0 });
    } else {
      np.state = state;
      set(E.now_playing, state, { ...np });
      set(E.player, state, { supported_features: 2, media_title: np.anime, media_series_title: np.episode_label, entity_picture: np.banner_https, media_duration: np.duration_s, media_position: np.position_s, media_position_updated_at: np.position_updated_at });
    }
  };
  setPlaying(playing);

  const calls = [];
  let hass;
  const emit = () => {
    hass = { ...hass, states: { ...states } };
    onChange && onChange(hass);
  };
  const later = (ms, fn) => setTimeout(() => (fn(), emit()), ms * delay);
  const targetKey = () => (TARGETS.find((x) => x.name === states[E.default_tv].state) || TARGETS[0]).key;

  // `jutsu_tv.*` without `return_response`: the service answers at once and works in the background
  function jutsuService(service, data) {
    if (service === "search") {
      later(450, () => {
        const q = String(data.query || "").toLowerCase().trim();
        const items = q.length < 2 ? [] : DATA.titles.filter((t) => t.title.toLowerCase().includes(q) || (t.title_en || "").toLowerCase().includes(q)).map((t) => ({ ...card(t), blurb: t.title_en, following: FOLLOWING.has(t.slug), source: "site" }));
        set(E.search_results, items.length, { query: String(data.query || "").trim().replace(/\s+/g, " "), items });
      });
    } else if (service === "recommend") {
      later(1300, () => set(E.recommendations, 5, buildRecs(data.text)));
    } else if (service === "browse_catalog") {
      later(500, () => {
        const q = String(data.query || "");
        const page = Number((q.match(/page=(\d+)/) || [])[1] || 1);
        let items = DATA.titles.map((t) => ({ ...card(t), blurb: blurb(t), following: FOLLOWING.has(t.slug), seasons: [], current: null, watching: false }));
        const g = (q.match(/genre=([^;]*)/) || [])[1];
        if (g) items = items.filter((_, i) => (i + g.length) % 3 !== 0);
        if (/sort=name/.test(q)) items.sort((a, b) => a.title.localeCompare(b.title, "ru"));
        set(E.catalog_results, items.length, { query: q, page, has_next: page < 3, items });
      });
    } else if (service === "select_anime") {
      if (!data.slug) set(E.selected_anime, "", {});
      else
        later(700, () => {
          const p = selectedPayload(data.slug, data.episode_path, lib);
          set(E.selected_anime, p.state, p.attributes);
        });
    } else if (service === "play") {
      if (start === "silent") return; // the service is down: nothing ever comes back
      const slug = data.anime || (data.episode_path ? data.episode_path.split("/")[0] : np.slug);
      const t = T[slug] || op;
      if (start === "refused") {
        // refused before a TV was asked (the site is down, nothing found): the service says so in `start` too
        const attrs = { ...states[E.now_playing].attributes };
        later(300, () => set(E.now_playing, "idle", { ...attrs, start: { phase: "failed", error: "refused", text: "jut.su не отвечает. Попробуй позже.", at: now() } }));
        return;
      }
      if (start === "app") {
        const st = { slug: t.slug, anime: t.title, episode_id: Number(data.episode_id) || 7, episode_label: "7 серия", target: data.target || targetKey(), poster: t.poster, poster_https: t.poster_https };
        const attrs = () => ({ ...states[E.now_playing].attributes });
        later(300, () => set(E.now_playing, "idle", { ...attrs(), start: { ...st, phase: "starting", step: "tv", since: now() } }));
        later(700, () => set(E.now_playing, "idle", { ...attrs(), start: { ...st, phase: "app", via: "app", at: now() } }));
        // the app reports what it plays (its /status): the sensor plays it, the bar shows it without the buttons
        later(1500, () => set(E.now_playing, "playing", { ...attrs(), ...st, title: t.title, via: "app", position_s: 120, duration_s: 1420, position_updated_at: now() }));
        return;
      }
      if (start === "tv_off") {
        const st = { slug: t.slug, anime: t.title, episode_id: Number(data.episode_id) || 7, episode_label: "7 серия", target: data.target || targetKey(), poster: t.poster, poster_https: t.poster_https };
        const attrs = () => ({ ...states[E.now_playing].attributes });
        later(300, () => set(E.now_playing, "idle", { ...attrs(), start: { ...st, phase: "starting", step: "tv", since: now() } }));
        later(2800, () => set(E.now_playing, "idle", { ...attrs(), start: { ...st, phase: "failed", error: "tv", text: "The TV did not wake.", at: now() } }));
        return;
      }
      Object.assign(np, { ...card(t), anime: t.title, title: t.title, episode_label: data.episode_path ? "следующая серия" : data.episode_id ? "выбранная серия" : "1 серия", position_s: 0, position_updated_at: now(), target: data.target || targetKey() });
      later(400, () => setPlaying("playing"));
    } else if (service === "continue") {
      np.position_updated_at = now();
      later(300, () => setPlaying("playing"));
    } else if (service === "switch_target") {
      np.target = data.target;
      later(400, () => setPlaying(np.state));
    } else if (service === "set_quality") {
      if (data.quality) np.quality = data.quality;
      later(200, () => setPlaying(np.state));
    } else if (service === "follow" || service === "unfollow") {
      const on = service === "follow";
      if (on) FOLLOWING.add(data.anime);
      else FOLLOWING.delete(data.anime);
      later(300, () => {
        for (const it of lib.items) it.following = FOLLOWING.has(it.slug);
        set(E.library, lib.items.length, { ...lib });
        const sel = states[E.selected_anime];
        if (sel.state === data.anime) set(sel.entity_id, sel.state, { ...sel.attributes, following: on });
      });
    }
  }

  async function callService(domain, service, data = {}) {
    calls.push([domain, service, data]);
    const id = data.entity_id;
    if (domain === "jutsu_tv") jutsuService(service, data);
    else if (domain === "media_player") {
      if (service === "media_pause") later(150, () => setPlaying("paused"));
      else if (service === "media_stop") later(200, () => setPlaying("idle"));
      else if (service === "media_next_track" || service === "media_previous_track") {
        const m = /(\d+) серия/.exec(np.episode_label);
        if (m) np.episode_label = np.episode_label.replace(m[0], `${Number(m[1]) + (service === "media_next_track" ? 1 : -1)} серия`);
        np.position_s = 0;
        np.position_updated_at = now();
        later(300, () => setPlaying("playing"));
      } else if (service === "media_seek") {
        np.position_s = Number(data.seek_position);
        np.position_updated_at = now();
        later(300, () => setPlaying(np.state));
      }
    } else if (domain === "select" && service === "select_option") set(id, data.option, states[id].attributes);
    else if (domain === "switch" && service === "toggle") set(id, states[id].state === "on" ? "off" : "on");
    emit();
  }

  hass = {
    states: { ...states },
    language: "ru",
    locale: { language: "ru" },
    themes: { darkMode: true },
    user: { name: "Test user", is_admin: true },
    callService,
    __calls: calls,
  };
  return hass;
}
