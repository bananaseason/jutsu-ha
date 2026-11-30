# jut.su fixtures

Anonymous jut.su pages (catalog, search, anime, episode with placeholder sources) are committed here as served
(windows-1251). Logged-in pages are synthetic: rebuilt in the site's markup with invented titles, slugs, ids and
placeholder hashes, so no fixture carries account data. Real logged-in captures stay local in `private/` (gitignored).

## Committed (anonymous pages and synthetic logged-in pages)

| File | Origin | Stripped |
|---|---|---|
| `catalog_page1.html` | `GET https://jut.su/anime/` (page 1 of the catalogue, 30 items, "Вперед" → `/anime/page-2/`) | `<style>` blocks, external `<script src>`, inline scripts without site globals |
| `search_ajax_van_pis.html` | `POST https://jut.su/anime/` with `ajax_load=yes&start_from_page=1&show_search=ван пис&anime_of_user=` (the catalogue's quick-search; 9 hits) | nothing |
| `catalog_browse_action_comedy_2024_2025.html` | `POST https://jut.su/anime/action-comedy/2024-and-2025/order-by-name/` with `ajax_load=yes&start_from_page=1&show_search=&anime_of_user=` (what the catalogue's filter panel sends; 23 items = a short last page; page 2 answers the literal `empty`) | nothing |
| `anime_oneepiece.html` | `GET https://jut.su/oneepiece/` — arcs (no seasons), 1180 episodes, 14 films, ongoing | as catalogue |
| `anime_shingekii-no-kyojin.html` | `GET https://jut.su/shingekii-no-kyojin/` — 4 numbered seasons (`/season-K/`), 2 films | as catalogue |
| `anime_naruuto.html`, `anime_naruuto_{season-1,season-2,season-3,film}.html` | `GET https://jut.su/naruuto/` and its section pages — a franchise hub: «Все серии аниме Наруто» over section tiles; the season pages have absolute episode links with `title` attributes and filler `<sup>` marks (220 / 500 / 293 episodes), the film page 11 plain links | `<style>` and `<script>` blocks |
| `episode_naruuto_3_120_anonymous.html` | `GET https://jut.su/naruuto/season-3/episode-120.html` — an episode of the /naruuto/ hub: `pview_id = "n942"`, the blob's `pview_category = "n"`, «<h1 class="video_h">Смотреть Боруто: 120 серия», an absolute next-episode link | `<style>`; scripts without `pview_` / `dle_login_hash` / `Base64.decode` |
| `episode_oneepiece_1_anonymous.html` | `GET https://jut.su/oneepiece/episode-1.html` — anonymous: `dle_login_hash = ''`, placeholder `pixel.png?{1080,720,480,360}` sources, the Jutsu+ gate (`tab_need_plus`), `pview_id = "685"` and the base64 `eval` blob with `pview_category = "3"` / `this_video_duration = 1500` | as catalogue, plus the achievements base64 script |
| `anime_queue_add_logged_in.html` | **synthetic** (queue add): the logged-in anime page of an anime the account never touched, rebuilt with an invented title/slug (`sample-detective`), id (`anime_fs_4242`, `pall_category = 4242`) and hashes, in the markup of a real logged-in anime page: the «Добавить в раздел «На очереди»» button (`div.add_to_anime_next_category`) and its `var pall_category` script. The site shows the button only while the account has no record of the anime; it is gone once the anime is in «На очереди» or has a watch history, and comes back after «Не показывать» on a never-watched anime | page chrome and account data |
| `home_logged_in.html` | **synthetic**: the logged-in front page `GET https://jut.su/` rebuilt with invented titles/slugs (`sample-*`) and invented ids in the markup of the real page: «На очереди» (3 `anime_next_block`s: one at 0 % with the progress line hidden, one at 11 %, one at 57 %; season paths; a thumbnail whose name differs from the slug), «Рекомендации» (2 `rec_all_anime_global` tiles, one with an HTML entity), «Новые серии» (an episode block whose title is not the anime page's, a manga chapter that must be skipped, an episode with the `ml_padding` label) | the account's queue, recommendations and ids |
| `anime_progress_logged_in.html` | **synthetic** (started episodes): the episode list of a logged-in anime page rebuilt with an invented title and slug (`sample-romance`, one 13-episode season), in the markup of a real logged-in page: finished episodes (1–5) carry `this_anime_was_watched` alone, started ones (6–8: 62 %, 10 %, 13 %) carry it plus a `span.a_dur_line` progress line inside the button, untouched ones (9–13) neither | page chrome, hashes and account data |

The filter panel of `catalog_page1.html` (`div.anime_choose_wall`: «Жанр» 12, «Тип» 19 — on the site these are themes (Меха, Школа,
Магия, …), «Год выпуска» 8 incl. «Онгоинг» and «до 2000», «Сортировка» 5) is what `catalog.filters()` parses; the site's own
script (`/templates/school/js/anime_sort.js`, not committed) builds `/anime/<genres and types joined by "-">/<years joined
by "-and-">/order-by-<name|count|date|add>/` and POSTs the quick-search form to it, 30 items per page.

Stripping only removes CSS and JS that no parser reads; every `RE_*` in `custom_components/jutsu_tv/jutsu/site.py` is pinned to one of
these files by `tests/unit/test_site_contract.py`. Logged-in variants used in tests are *synthesised* from the anonymous
episode page by `tests/unit/conftest.py::logged_in_page` (hash filled in, `pixel.png` → `https://example.invalid/...mp4`,
`episode_logged_start = N`), which is the expected shape of a logged-in episode page.

The progress semantics in `jutsu/progress.py` come from the site's player bundle
(`/templates/school/js/custom_player.js`, not committed — it is the site's code).

## Local logged-in captures

Contract tests marked with `skipif` read real logged-in pages from `tests/unit/fixtures/jutsu/private/`
(gitignored) when they exist and are skipped otherwise:

- `anime_oneepiece.html`: `site.WATCHED_BUTTON_MARK = "this_anime_was_watched"` marks watched episode buttons
  (`test_watched_mark_matches_the_logged_in_capture`);
- `catalog.html`: `site.CATALOG_VIEWED_CLASS = "this_anime_is_viewed"` marks catalogue items in the account's list
  (`test_catalog_viewed_class_matches_the_logged_in_capture`);
- `home.html` (windows-1251 already decoded): the front page of a logged-in account
  (`test_home_page_matches_the_logged_in_capture`).

The committed tests never need them: they use the synthetic pages above and the logged-in variants that
`tests/unit/conftest.py::logged_in_anime_page` / `logged_in_catalog` build from the anonymous fixtures.

## The front page

The logged-in `https://jut.su/` is the account's own "continue watching" page: its blocks are
«На очереди» (`anime_next_block`: the exact next episode of every started anime, in the site's order, with a progress
line and the widget's `indabid`/`indabcat` = `pview_id`/`pview_category`), «Рекомендации» (`rec_all_anime_global`) and «Новые
серии» (`media_content` with `media_link l_e_m_l`; manga chapters lack that class). `anime_next_image_watched` is an
empty `<div>` on every entry, so `QueueItem.watched` stays `False` unless the div carries a modifier class or content.
