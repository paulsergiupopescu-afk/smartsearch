# Smart Search + Media Hub

A self-hosted search app for **[slskd](https://github.com/slskd/slskd)** (Soulseek) that understands what you
*mean*. It can also search torrents (Jackett + qBittorrent) and DC++ (AirDC++). It comes with two web
interfaces that share one login:

| Interface | Address | Best for |
|---|---|---|
| **Smart Search** (classic) | `http://<server>:5031/` | desktop browser, power features, every filter |
| **Media Hub** (new) | `http://<server>:5031/hub/` | phone: an iPhone-style app you add to your Home Screen |

<p align="center">
  <img src="docs/hub-home.png" width="260" alt="Media Hub home screen">
  &nbsp;&nbsp;
  <img src="docs/classic-home.png" width="260" alt="Smart Search classic search page">
</p>

Pure Python standard library, no dependencies, one container.

> Smart Search is a search and automation tool. You are responsible for what you download and share, and for
> following the rules of the networks, trackers and hubs you use.

---

## Contents

1. [What it does](#1-what-it-does)
2. [What you need](#2-what-you-need)
3. [Install, step by step](#3-install-step-by-step)
4. [Put Media Hub on your phone](#4-put-media-hub-on-your-phone)
5. [Using it](#5-using-it)
6. [Optional extras](#6-optional-extras) (torrents, DC++, Discogs, library badges, organizer, YouTube, Wii, host tools)
7. [All settings](#7-all-settings)
8. [Access from outside your home (HTTPS)](#8-access-from-outside-your-home-https)
9. [Updating](#9-updating)
10. [Troubleshooting](#10-troubleshooting)
11. [Project layout](#11-project-layout)

---

## 1. What it does

Type `maddona like a prayer cassete`, `9 25844-4` or `nevermind nirvana original us cassette`, and Smart Search:

- fixes typos in artist names (MusicBrainz / Discogs) and format words (`cassete`, `tape`, `mc` → Cassette),
- turns **catalog numbers**, Discogs / MusicBrainz links and even **shop links** (Amazon, eBay, Discogs listings)
  into the exact release,
- runs several Soulseek searches at once, groups the results into whole **folders (albums)**, and scores how closely
  each folder matches the exact version you asked for (tracks, order, lengths, format, catalog number),
- merges identical folders shared by several people ("mirrors"), and downloads the whole folder with one tap.

Besides albums:

- **Search everything**: movies, TV, sports, music, audiobooks, books, games, software, across Soulseek, torrents and DC++.
- **Music catalog**: browse Discogs by genre, style, decade, format and country, artist pages, **Dynamic Range** values
  for each edition (pick the best-sounding master), "Best DR first" sorting.
- **Shelves** of rare formats that exist right now: **Cassettes**, **Reel-to-reel**, **Japan pressings**
  (Japan CD, SHM-CD, Blu-spec, UHQCD, SACD, vinyl with OBI).
- **Exact pressing** finder.
- **Movies & TV** catalog with collections, **Sports** game finder (league, week, date, team), **Games** with
  GameTDB covers for Wii.
- **Watching / Wanted**: things you are looking for. They are re-searched every 6 hours and (if you allow it)
  downloaded automatically when a copy that passes the checks appears.
- **Downloads** page for qBittorrent + slskd + DC++ together: priority, pause, retry, automatic Soulseek retry
  with back-off, and source colours (Soulseek blue, torrents green, DC++ orange, YouTube red).

---

## 2. What you need

| Needed | Why | Required? |
|---|---|---|
| A computer that stays on (home server, NAS, Raspberry Pi 4/5, old laptop) | runs it all | yes |
| **Docker** with the compose plugin | runs Smart Search | yes (or Python 3.11+, see [3b](#3b-without-docker)) |
| **slskd** with a web login | Soulseek search + downloads | yes |
| A Soulseek account | slskd needs one (free, slskd creates it on first login) | yes |
| Jackett + qBittorrent | torrent results + downloads | optional |
| AirDC++ Web Client | DC++ results + downloads | optional |
| Discogs personal token | faster lookups, cover art in the catalog | optional |

---

## 3. Install, step by step

### Step 1: Install Docker

If `docker compose version` already prints a version, skip this step.

- **Linux (Debian / Ubuntu / Raspberry Pi OS):**
  ```bash
  curl -fsSL https://get.docker.com | sh
  sudo usermod -aG docker $USER     # then log out and back in
  ```
- **Windows / macOS:** install [Docker Desktop](https://www.docker.com/products/docker-desktop/).

Check it works:

```bash
docker compose version
```

### Step 2: Have slskd running

**Already run slskd?** Note three things and go to Step 3:
its address (for example `http://192.168.1.50:5030`), its web **username** and its web **password**.

**Don't have slskd yet?** The `docker-compose.yml` in this repo has a ready slskd block. You will switch it on in Step 4.

### Step 3: Download Smart Search

```bash
git clone https://github.com/paulsergiupopescu-afk/smartsearch.git
cd smartsearch
```

(No git? On the GitHub page press **Code → Download ZIP**, unzip it, and open a terminal in that folder.)

### Step 4: Fill in your settings

Make your own settings file from the example:

```bash
cp .env.example .env
```

Open `.env` in any text editor (`nano .env`) and set **these four lines**. Everything else can stay empty for now.

```ini
SLSKD_URL=http://192.168.1.50:5030     # where slskd is (see the note below)
SLSKD_USER=slskd                       # your slskd web username
SLSKD_PASS=your-slskd-password         # your slskd web password
SECRET=paste-a-long-random-string-here
```

Make the `SECRET` with:

```bash
openssl rand -hex 32
```

**Which `SLSKD_URL`?**

| Your situation | Use |
|---|---|
| slskd runs on another machine, or with plain `docker run` | `http://<that machine's IP>:5030` |
| slskd runs on this machine, but in a different compose project | `http://<this machine's IP>:5030` (simplest), or join its network: see the end of `docker-compose.yml` |
| You switch on the slskd block in this repo's `docker-compose.yml` | `http://slskd:5030` (the default) |

**Want slskd from this repo?** Open `docker-compose.yml`, remove the `#` in front of every line of the
`slskd:` block, and fill in your Soulseek username / password and a download folder. Use the same
`SLSKD_USERNAME` / `SLSKD_PASSWORD` there as `SLSKD_USER` / `SLSKD_PASS` in `.env`.

### Step 5: Start it

```bash
docker compose up -d --build
```

The first time it takes a minute to build. Check that it runs:

```bash
docker compose logs -f smartsearch
```

You should see a line like `smartsearch on :5031 -> http://...`. Press `Ctrl+C` to stop watching the log;
Smart Search keeps running.

### Step 6: Open it

In a browser on any device in your home network:

- Classic: `http://<server-ip>:5031/`
- Media Hub: `http://<server-ip>:5031/hub/`

Sign in with your **slskd username and password**. Smart Search asks slskd whether they are right, so there
are no separate accounts. After 5 wrong passwords an address is locked out for 15 minutes.

Find the server's IP with `hostname -I` (Linux) or in your router's list of devices.

That's it. Try a search like `pink floyd animals vinyl`.

### 3b. Without Docker

Needs Python 3.11 or newer and nothing else:

```bash
cd app
SLSKD_URL=http://localhost:5030 SLSKD_USER=slskd SLSKD_PASS=change-me \
SECRET=$(openssl rand -hex 32) DATA_DIR=./data LIBRARY_DIR=/path/to/media python3 server.py
```

Run it as a systemd service, in `tmux`, or under any process manager you like.

---

## 4. Put Media Hub on your phone

Media Hub is built to feel like a native app.

**iPhone (Safari):**
1. Open `http://<server-ip>:5031/hub/` and sign in.
2. Tap the **Share** button (square with an arrow).
3. Tap **Add to Home Screen** → **Add**.
4. Open it from the new **Media Hub** icon: it runs full screen, without the browser bars.

**Android (Chrome):** open the same address, tap **⋮** → **Add to Home screen** (or **Install app**).

> For use outside your home Wi-Fi, see [section 8](#8-access-from-outside-your-home-https).
> A phone app on plain `http://` only works on your home network.

The classic Smart Search can be added the same way (address `/`).

---

## 5. Using it

### Media Hub (phone)

The bottom bar has six tabs:

| Tab | What's there |
|---|---|
| **Home** | one search box for everything, category tiles, the 3 newest downloads, your watch list, recent searches |
| **Downloads** | every download from slskd, qBittorrent and DC++: tap a row for actions (pause, priority, retry, remove, re-file) |
| **Music** | Discogs catalog with filters, artist pages, Cassettes, Reel-to-reel, Japan, Exact pressing, Watching |
| **Movies** | film collections and TV; tap a film for 4K / 1080p / VHS copies |
| **Sports** | pick a league + week or date (+ team) to find a game |
| **Games** | platforms, GameTDB shelves and covers for Wii |

Tips:

- **Paste a link** (Discogs, MusicBrainz, Amazon, eBay) into any search box: Media Hub finds that exact release.
- In search results, the **DR** pill shows each edition's dynamic range; the "Dynamic range · N editions" card lists them all.
- **⭐ Watching**: add an album or film you can't find yet. It is checked every 6 hours.
- The **⚙** button (top right) has a link to the classic Smart Search and **Sign out**.

### Smart Search (classic, desktop)

- **Search**: type anything, pick a category and a source (Everywhere / Soulseek / Torrents / DC++).
- **Album finder** (`#/album`): the full pressing-matching engine with the per-folder score and evidence.
- **Movies**, **Music**, **Wanted**, **Downloads** tabs, like in Media Hub but with more filters.

### How to read a result

- The **score** (%) says how well a folder matches what you asked for. Green = exact version.
- **Mirrors** = the same folder shared by several people. More mirrors = faster, safer download.
- Warnings like *"nothing says it was ripped from cassette"* mean the folder is *named* like a tape but has
  no proof the audio came from one.

---

## 6. Optional extras

Each extra is switched on in `.env`. After any change to `.env`, restart:

```bash
docker compose up -d
```

### Torrents (Jackett + qBittorrent)

```ini
JACKETT_URL=http://192.168.1.50:9117
JACKETT_KEY=your-jackett-api-key          # Jackett web UI, top right
QBIT_URL=http://192.168.1.50:8080
QBIT_USER=admin
QBIT_PASS=your-qbittorrent-password
SAVE_ROOT=/downloads                      # as qBittorrent sees it
```

Each category is saved to `SAVE_ROOT/<Category>` (Movies, TV, Music...). Change one with `SAVE_MUSIC=/somewhere`,
`SAVE_AUDIOBOOKS=...` and so on. Smart Search creates qBittorrent categories named `ss-<category>`.
Indexers listed in `PRIVATE_INDEXERS` (comma separated Jackett ids) are never searched automatically.

### DC++ (AirDC++ Web Client)

```ini
DCPP_URL=http://192.168.1.50:5600
DCPP_USER=...
DCPP_PASS=...
DCPP_TARGET=/Downloads/
```

DC++ hubs allow about one search per minute, so DC++ results come in later than the others.

### Discogs token (faster, with covers)

Get a free personal token at <https://www.discogs.com/settings/developers> → **Generate new token**, then:

```ini
DISCOGS_TOKEN=your-token
```

Without it everything still works, just slower (Discogs allows ~25 requests per minute without a token),
and the catalog shows fewer cover images.

### "Already in your library" badges

Mount your media read-only in `docker-compose.yml`:

```yaml
    volumes:
      - ./data:/data
      - /path/to/media:/media:ro
```

Folders it looks at inside: `Movies`, `Videos`, `TV`, `Music` / `music`, `Audiobooks` / `audiobooks`, `Books` / `books`.

### Your own organizer (Sync button)

Smart Search doesn't move or tag files itself. If you have an organizer (beets, a script, a \*arr app), set
`ORGANIZER=1` and Smart Search shows a **Sync** button that talks to it through plain files in `DATA_DIR`:

| File | Written by | Meaning |
|---|---|---|
| `sync-request` | Smart Search | JSON `{"subs": bool, "max": int, "t": epoch}`: run your organizer now, then delete the file |
| `sync-status.json` | your organizer | `{"state": "waiting"\|"running"\|"done"\|"error", "finished": epoch, "log": ["line", ...]}` |
| `sports-request` | Smart Search (`SPORTS_SORTER=1`) | run your sports sorter now, then delete the file |
| `sports-status.json` | your sorter | like above, plus `"summary"`, `"error"`, `"unsorted": [names]` |
| `intents.json` | Smart Search | `{folder: {"cat", "title", "t"}}`: what category each Soulseek / DC++ download was grabbed as |

A systemd `.path` unit watching `sync-request` is the easiest trigger. If `ORGANIZER_LOG` points at a log whose
lines look like `2026-01-01 12:00:00,000 MUSIC  Some Folder -> /library/Music/Artist/Album`, the Downloads page
shows where each finished download ended up.

### YouTube source

1. In `docker-compose.yml`, uncomment the `args:` / `WITH_YTDLP: "1"` lines under `build:`.
2. In `.env`, set `YOUTUBE=1`.
3. `docker compose up -d --build`

Searching then includes YouTube. Smart Search does **not** download from YouTube itself: **Get** writes a job
to `DATA_DIR/yt-queue/<id>.json` (`{"id", "url", "cat", "title", "folder", "playlist", "audio"}`). A worker you run
on the host (yt-dlp + ffmpeg) should pick it up (delete the queue file), download it, and keep updating
`DATA_DIR/yt-status/<id>.json` (start from the copy Smart Search wrote there; set `"state"` to `"Downloading"`, then
`"Done"`, `"Failed"` or `"Cancelled"`, plus `"progress": 0..1`, `"speed"`, `"eta"`, `"size"`, `"dest"` and
`"finished": epoch`). Stop if `DATA_DIR/yt-cancel/<id>` appears.

### Wii games

The Games page shows the GameTDB catalog and covers without any setup. To see which games you already have, mount
your games folder and point `GAMES_DIR` at it (default `/media/Games`; folders with "Wii" in the name are scanned).

### Host tools (advanced)

`HOST_TOOLS=1` turns on the parts that need scripts running **on your host**, outside the container:
the **Tape Lab** queue (speed / azimuth / EQ correction of analog rips) and its correction reports, the
**Progress** and **Settings** (control panel) pages in the classic UI, and the **Library**, album pages,
lyrics and "Needs you" cards in Media Hub.

Those host scripts are **not part of this repository**. Leave `HOST_TOOLS` empty unless you write your own runner.
With it off, these screens are hidden and the API answers `409` to control requests.

If you do write one, the protocol is files in `DATA_DIR/control/`:

- Each button press creates `requests/<id>.json`: `{"id", "action": "group.verb", "args": {...}, "confirm", "t"}`.
- Your runner executes it (only actions you allow!), deletes the request and keeps updating
  `results/<id>.json`: `{"id", "action", "title", "state": "queued|running|done|error", "lines": [...], "started", "finished"}`.
- Optional: `library.json` (`{"albums": [...], "trash": [...]}`) feeds the Media Hub library, and
  `cards.json` feeds the "Needs you" cards. Tape Lab reports are read from `TAPELAB_REPORTS` (mount it read-only).

---

## 7. All settings

Everything is an environment variable in `.env`. See [`.env.example`](.env.example) for the annotated file.

| Variable | Default | Meaning |
|---|---|---|
| `SLSKD_URL` | `http://slskd:5030` | slskd address as seen from Smart Search |
| `SLSKD_USER` / `SLSKD_PASS` | | slskd web login (also your Smart Search login) |
| `SLSKD_PUBLIC_URL` | | link to the slskd UI shown in the header |
| `PORT` | `5031` | listen port |
| `SECRET` | random | cookie signing key; if empty, everyone is signed out on every restart |
| `COOKIE_SECURE` | off | `1` when served over HTTPS |
| `DATA_DIR` | `/data` | history, watch list, intents, auto-retry state |
| `LIBRARY_DIR` | `/media` | read-only media library, for the "already in your library" badges |
| `DISCOGS_TOKEN` | | Discogs personal access token |
| `JACKETT_URL` / `JACKETT_KEY` | | turns on torrent search |
| `PRIVATE_INDEXERS` | | Jackett indexer ids never searched automatically |
| `QBIT_URL` / `QBIT_USER` / `QBIT_PASS` | | turns on torrent downloads |
| `QBIT_CATEGORY` | `smartsearch` | category used by the classic album finder |
| `SAVE_ROOT` | `/downloads` | qBittorrent save root; each category gets `SAVE_ROOT/<Category>` |
| `SAVE_<CATEGORY>` | | per-category save path, e.g. `SAVE_MUSIC` |
| `DEST_<CATEGORY>` | | label shown in the UI instead of the path |
| `INCOMPLETE_DIR` | | qBittorrent "keep incomplete torrents in" folder |
| `PROTECTED_PATHS` | | torrents seeding from these paths are never moved |
| `DCPP_URL` / `DCPP_USER` / `DCPP_PASS` / `DCPP_TARGET` | | DC++ through AirDC++ Web Client |
| `ORGANIZER` / `SPORTS_SORTER` | off | show the Sync / Sort sports buttons |
| `ORGANIZER_LOG` | `/organizer/organizer.log` | organizer log shown on the Downloads page |
| `YOUTUBE` | off | YouTube source (needs yt-dlp + your worker) |
| `GAMES_DIR` | `/media/Games` | games folder for the Wii page |
| `HOST_TOOLS` | off | Tape Lab / control panel / library pages (needs your host runner) |
| `TAPELAB_REPORTS` | `/tlreports` | folder with Tape Lab JSON reports |

Categories: `movies`, `tv`, `sports`, `anime`, `music`, `audiobooks`, `books`, `games`, `software`, `other`.

---

## 8. Access from outside your home (HTTPS)

Smart Search speaks plain HTTP. **Don't expose port 5031 to the internet directly**: the login is your slskd password.
Pick one:

- **Tailscale (easiest, private):** install Tailscale on the server and your phone, then on the server
  `tailscale serve --bg --https=443 http://127.0.0.1:5031`. Open `https://<server>.<tailnet>.ts.net/hub/`.
- **Reverse proxy (Caddy, nginx, Traefik) with a domain:** Caddy example:
  ```
  search.example.com {
      reverse_proxy 127.0.0.1:5031
  }
  ```
- **Cloudflare Tunnel**: point it at `http://localhost:5031`.

Then set `COOKIE_SECURE=1` in `.env` (or make sure the proxy sends `X-Forwarded-Proto: https`) and restart.
Add Media Hub to your phone's Home Screen again from the HTTPS address.

---

## 9. Updating

```bash
cd smartsearch
git pull
docker compose up -d --build
```

Your settings (`.env`) and data (`./data`) are kept. Read the [changelog](CHANGELOG.md) for new settings.

---

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| **"Can't reach slskd to check the password"** | `SLSKD_URL` is wrong or slskd is down. From the server: `curl http://<slskd>:5030` must answer. Inside Docker, `localhost` means the container itself: use the machine's IP instead. |
| **"Wrong username or password"** | Use the slskd **web** login (slskd's `web.authentication` username / password), not your Soulseek account. |
| **"Too many wrong passwords"** | Wait 15 minutes. |
| **Signed out after every restart** | Set `SECRET` in `.env`. |
| **Can't sign in over HTTPS / keeps asking to sign in** | Set `COOKIE_SECURE=1`, or the opposite: remove it if you use plain `http://`. |
| **No torrent results** | Check `JACKETT_URL` / `JACKETT_KEY`; in Jackett, test the indexers. The classic Search page lists indexer health at the bottom. |
| **Album search is slow (about a minute)** | Normal without a Discogs token: add `DISCOGS_TOKEN`. |
| **"Discogs didn't answer (rate limit?)"** | Wait a minute, or add a Discogs token. |
| **Soulseek finds nothing for a phrase** | The Soulseek server silently drops some words; Smart Search retries with variants. Try fewer words or the catalog number. |
| **slskd answers 409** | slskd is reconnecting to Soulseek. Smart Search waits and retries by itself. |
| **Media Hub on the phone looks like a web page, not an app** | Open it from the Home Screen icon, not from the browser. |
| **I don't see Progress / Settings / Tape Lab** | They need `HOST_TOOLS=1` and your own host runner, see [Host tools](#host-tools-advanced). |
| **Anything else** | `docker compose logs --tail 100 smartsearch` shows the error. |

Search rate: all Soulseek searches go through one queue (3 s apart, max 100 per 10 minutes, identical searches cached
for 15 minutes) so the Soulseek server doesn't kick you for flooding.

---

## 11. Project layout

```
app/
  server.py     HTTP server, login, slskd / qBittorrent clients, album finder (query parsing, pressings, scoring)
  engine.py     universal search: categories, Jackett fan-out, Soulseek / DC++ jobs, downloads dashboard, routes
  music.py      music catalog (Discogs, MusicBrainz, Deezer covers), Dynamic Range
  films.py      film catalog (Wikidata, Cinemeta)
  dr.py         Dynamic Range Database lookup
  dcpp.py       DC++ source through the AirDC++ Web Client API
  reel.py       Reel-to-reel shelf          cass.py    Cassette shelf          japan.py   Japan pressings shelf
  want.py       Watching / Wanted (re-search every 6 h, optional auto-grab)
  shoplink.py   Amazon / eBay / Discogs links -> exact release
  art.py        artwork (Cover Art Archive, Deezer, IMDb posters)
  wii.py        Wii catalog + covers (GameTDB)
  ytsrc.py      YouTube source (optional)
  ctl.py, report.py   host tools API (optional, HOST_TOOLS=1)
  index.html    classic Smart Search UI (one file, no build step)
  deck/         Media Hub (index.html + manifest + icons), served at /hub/ and /deck/
```

## License

MIT, see [LICENSE](LICENSE).
