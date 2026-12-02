# Changelog

## 2026-12-02: Media Hub

**New: Media Hub**, a phone app at `/hub/` (also `/deck/`). Same login as Smart Search. Add it to your
Home Screen (README section 4). Tabs: Home, Downloads, Music, Movies, Sports, Games.

New features (in both interfaces where it fits):

- **Shop links**: paste an Amazon, eBay or Discogs listing into a search box to find that exact release.
- **Dynamic Range** in search results: a DR pill per result, a list of every edition, "Best DR first" sorting.
- **Shelves**: Cassettes, Reel-to-reel and **Japan pressings** (Japan CD, SHM-CD, Blu-spec, UHQCD, SACD, OBI vinyl).
- **Watching / Wanted**: things you are looking for are re-searched every 6 hours, with optional auto-download.
- **Games**: platform pages and the Wii catalog with GameTDB covers.
- **Artwork** everywhere (Cover Art Archive, Deezer, film posters) and cleaner names on the Downloads page.
- Downloads: source colours, more actions per row, retry-all.
- Login: 5 wrong passwords lock that address out for 15 minutes.

New settings (all optional, see `.env.example`):

| Setting | What it does |
|---|---|
| `YOUTUBE=1` | YouTube as a search source. Needs build arg `WITH_YTDLP=1` and your own download worker. |
| `GAMES_DIR` | your games folder, for "already have it" on the Wii page |
| `HOST_TOOLS=1` | advanced: Tape Lab, Progress, control panel and library pages; needs your own host runner |
| `TAPELAB_REPORTS` | folder with Tape Lab reports (only with `HOST_TOOLS=1`) |

Upgrading: `git pull && docker compose up -d --build`. Nothing to change in an existing `.env`.

## 2026-11-26: first public release

Smart Search: typo- and catalog-number-aware Soulseek album finder with pressing scoring, universal search
over Soulseek, torrents and DC++, music and film catalogs, downloads dashboard, Soulseek auto-retry.
