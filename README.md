# Smart Search

A self-hosted search front end for **[slskd](https://github.com/slskd/slskd)** (Soulseek) that understands what you
*mean*, with optional torrent search (Jackett + qBittorrent) and DC++ search (AirDC++), all in one mobile-friendly web app.

Type `maddona like a prayer cassete`, `9 25844-4` or `nevermind nirvana original us cassette` and Smart Search:

- fixes typos in artist names (MusicBrainz / Discogs fuzzy matching) and format words (`cassete`, `tape`, `mc` → Cassette),
- resolves **catalog numbers** and pasted Discogs / MusicBrainz links to an exact release,
- builds a **pressing fingerprint** (tracklist, track lengths, catalog numbers, country, year, label),
- runs several Soulseek search variants (with a wildcard trick for phrases the Soulseek server silently drops),
- groups results into whole **folders (releases)**, browses the best ones and scores how closely each matches
  the exact version you asked for: tracks, order, lengths, format, catalog number, demo/live/remix penalties,
- merges identical folders shared by several users ("mirrors") and queues the whole folder in slskd with one tap.

Beyond albums it has a universal search (movies, TV, sports, music, audiobooks, books, games, software) across
Soulseek, torrents and DC++, browse pages, a music catalog explorer with Dynamic Range DB values, a film catalog,
a downloads dashboard (qBittorrent + slskd + DC++) with automatic torrent priority and Soulseek auto-retry,
and a PWA manifest so it installs on a phone's home screen.

Pure Python standard library, no dependencies. One container.

> Smart Search is a search and automation tool. You are responsible for what you download and share, and for
> following the rules of the networks, trackers and hubs you use.

---

## Requirements

| Needed | What for |
|---|---|
| **slskd** with a web login | Soulseek search + downloads (required) |
| Docker (or just Python 3.11+) | running Smart Search |
| Jackett + qBittorrent | *optional*: torrent results and downloads |
| AirDC++ Web Client | *optional*: DC++ results and downloads |
| Discogs token | *optional*: faster lookups + cover art |

## Quick start (Docker)

```bash
git clone https://github.com/paulsergiupopescu-afk/smartsearch.git
cd smartsearch
cp .env.example .env
# edit .env: SLSKD_URL, SLSKD_USER, SLSKD_PASS and a SECRET (openssl rand -hex 32)
docker compose up -d --build
```

Open `http://<server>:5031` and sign in with your **slskd** username and password. Smart Search checks them
against slskd itself, so there are no separate accounts.

If slskd runs in another compose project, either join its network (see the bottom of `docker-compose.yml`)
or set `SLSKD_URL=http://<host-ip>:5030`.

## Without Docker

```bash
cd app
SLSKD_URL=http://localhost:5030 SLSKD_USER=slskd SLSKD_PASS=change-me \
SECRET=$(openssl rand -hex 32) DATA_DIR=./data python3 server.py
```

Run it as a systemd service, under a process manager, or however you like; it only needs Python 3.11+.

## Configuration

Everything is set with environment variables (see [`.env.example`](.env.example) for the full annotated list).

| Variable | Default | Meaning |
|---|---|---|
| `SLSKD_URL` | `http://slskd:5030` | slskd address as seen from Smart Search |
| `SLSKD_USER` / `SLSKD_PASS` | | slskd web login (also your Smart Search login) |
| `SLSKD_PUBLIC_URL` | | link to the slskd UI shown in the header |
| `PORT` | `5031` | listen port |
| `SECRET` | random | cookie signing key; set it or everyone is signed out on restart |
| `COOKIE_SECURE` | off | set to `1` when served over HTTPS |
| `DATA_DIR` | `/data` | history, intents, auto-retry state |
| `LIBRARY_DIR` | `/media` | read-only media library for "already in your library" badges |
| `DISCOGS_TOKEN` | | optional Discogs personal access token |
| `JACKETT_URL` / `JACKETT_KEY` | | enables torrent search |
| `PRIVATE_INDEXERS` | | Jackett indexer ids never queried automatically |
| `QBIT_URL` / `QBIT_USER` / `QBIT_PASS` | | enables torrent downloads |
| `SAVE_ROOT` | `/downloads` | qBittorrent save root; each category gets `SAVE_ROOT/<Category>` |
| `SAVE_<CATEGORY>` | | per-category save path, e.g. `SAVE_MUSIC`, `SAVE_AUDIOBOOKS` |
| `DEST_<CATEGORY>` | | label shown in the UI instead of the path |
| `INCOMPLETE_DIR` | | qBittorrent "keep incomplete torrents in" folder |
| `PROTECTED_PATHS` | | torrents seeding from these paths are never moved |
| `DCPP_URL` / `DCPP_USER` / `DCPP_PASS` | | enables DC++ through AirDC++ Web Client |
| `DCPP_TARGET` | `/Downloads/` | AirDC++ download folder |
| `ORGANIZER` / `SPORTS_SORTER` | off | show the Sync / Sort sports buttons (see below) |

Categories: `movies`, `tv`, `sports`, `anime`, `music`, `audiobooks`, `books`, `games`, `software`, `other`.
Smart Search creates qBittorrent categories named `ss-<category>` with those save paths.

### HTTPS / remote access

Smart Search speaks plain HTTP. Put it behind whatever you already use (Caddy, nginx, Traefik, Tailscale Serve,
Cloudflare Tunnel...) and set `COOKIE_SECURE=1`, or let the proxy send `X-Forwarded-Proto: https`.
Don't expose it to the internet without HTTPS: the login is your slskd password.

## Organizer hooks (optional)

Smart Search doesn't move or tag files itself. If you have your own organizer (beets, a script, a *arr app...),
it can be wired to the **Sync** button with plain files in `DATA_DIR`:

| File | Written by | Meaning |
|---|---|---|
| `sync-request` | Smart Search (`ORGANIZER=1`) | JSON `{"subs": bool, "max": int, "t": epoch}`: run your organizer now, then delete the file |
| `sync-status.json` | your organizer | `{"state": "waiting"\|"running"\|"done"\|"error", "finished": epoch, "log": ["line", ...]}` |
| `sports-request` | Smart Search (`SPORTS_SORTER=1`) | run your sports sorter now, then delete the file |
| `sports-status.json` | your sorter | like above, plus `"summary"`, `"error"`, `"unsorted": [names]` |
| `intents.json` | Smart Search | `{folder name: {"cat", "title", "t"}}`: what category each Soulseek/DC++ download was grabbed as, so your organizer can tell an audiobook from an album |

A systemd `.path` unit watching `sync-request` is the easiest trigger. If `ORGANIZER_LOG` points at a log whose lines
look like `2026-01-01 12:00:00,000 MUSIC  Some Folder -> /library/Music/Artist/Album`, the Downloads page shows it and
marks each finished download with where it ended up.

## Tips

- **Soulseek search rate.** Every search goes through one shared queue (3 s apart, max 100 per 10 minutes, identical
  searches cached for 15 minutes), so the Soulseek server doesn't kick you for flooding.
- **Discogs** without a token is limited to ~25 requests per minute, so an album search takes about a minute.
  A free personal token roughly halves that.
- **DC++ hubs** allow about one search per minute; DC++ results arrive later than the others.
- slskd answers HTTP 409 while it is reconnecting to Soulseek; Smart Search waits and retries.

## Project layout

```
app/
  server.py    HTTP server, login, slskd/qBittorrent clients, album finder (query parsing, pressings, scoring)
  engine.py    universal search: categories, Jackett fan-out, Soulseek/DC++ jobs, downloads dashboard, priority
  music.py     music catalog explorer (Discogs, MusicBrainz, Deezer covers)
  films.py     film catalog (Wikidata, Cinemeta)
  dr.py        Dynamic Range Database lookup
  dcpp.py      DC++ source via AirDC++ Web Client API
  index.html   the whole web UI (single file, no build step)
```

## License

MIT, see [LICENSE](LICENSE).
