"""Build Spotify queues from listening on the station and similar-artist radio."""

from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import os
import re
import sqlite3
import subprocess
import time
import threading
import urllib.error
import urllib.parse
import urllib.request

import jarvis_tools as jt


HISTORY_FILE = jt.ZC.get_data_dir() / "spotify_listening.sqlite3"
TRACK_URI = re.compile(r"spotify:track:[a-zA-Z0-9]{22}")
QUIET_VERSION = re.compile(r"\b(?:acoustic|hushed|slowed|piano version|voice memo|акустика|акустическая версия)\b", re.I)
PLAY_LINE = re.compile(
    r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+: playing '
    r'(spotify:track:[a-zA-Z0-9]{22}) "(.*?)" by "(.*?)" \[([\d:]+) / ([\d:]+)\]$'
)
NETWORK_ERRORS = (OSError, ValueError)
STATION_ERRORS = (OSError, ValueError, subprocess.SubprocessError)
MIX_TOOL = {
    "type": "function",
    "function": {
        "name": "spotify_play_mix",
        "description": (
            "Подобрать и сразу включить музыку в Spotify по истории колонки. Используй, когда пользователь "
            "поручает выбрать, что будет играть. Учитывай смысл, настроение, задачу и предыдущие реплики, "
            "включая согласие на предложенную подборку и просьбу заменить неудачную музыку. "
            "Режим top включает самые прослушанные записи за год."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["similar", "top"], "description": "similar — подобрать по вкусу, top — включить его самые прослушанные треки"},
                "mood": {"type": "string", "enum": ["any", "upbeat", "calm"], "description": "Подходящая энергия для активности, настроения или уточнения из диалога"},
                "genre": {"type": "string", "description": "Английское название жанра, если пользователь хочет именно этот жанр"},
                "new_only": {"type": "boolean", "description": "true, если просят только новые или ещё не слышанные записи, новых артистов или новинки"},
                "freshness": {"type": "string", "enum": ["none", "month", "recent", "year"], "description": "Свежесть релизов: month — новинки за этот/последний месяц, recent — свежие релизы последних месяцев, year — новинки этого года, none — без ограничения по дате"},
                "reference_artist": {"type": "string", "description": "Имя исполнителя, если он служит ориентиром для похожей музыки, в том числе из предыдущих реплик"},
                "top_year": {"type": "integer", "description": "Календарный год для режима top. Раскрой относительный год по дате в системном сообщении. Если год не назван, оставь пустым."},
            },
            "required": ["mode"],
        },
    },
}


_name = jt._spotify_name


def _seconds(value: str) -> int:
    return sum(int(part) * 60**i for i, part in enumerate(reversed(value.split(":"))))


def parse_plays(log: str) -> tuple[list[tuple], set[tuple]]:
    plays = {}
    seen = set()
    previous = None
    for line in log.splitlines():
        match = PLAY_LINE.fullmatch(line)
        if not match:
            continue
        stamp, uri, title, artist, position, duration = match.groups()
        at = int(datetime.datetime.fromisoformat(stamp).replace(tzinfo=datetime.timezone.utc).timestamp())
        position, duration = _seconds(position), _seconds(duration)
        seen.add((_name(title), _name(artist)))
        if previous and uri == previous[0] and 0 <= at - previous[1] <= 35 and position >= previous[2]:
            _, last_at, last_pos, start, listened = previous
            # Count elapsed playback, not the new position after a seek.
            listened += min(position - last_pos, at - last_at)
        else:
            start, listened = at, 0
        previous = (uri, at, position, start, listened)
        if duration and listened >= min(85, max(20, duration * 0.6)):
            plays[(uri, start)] = (uri, start, title, artist, listened)
    return list(plays.values()), seen


def _history(year: int | None) -> tuple[list[tuple], set[tuple]]:
    try:
        log = jt._station_ssh("tail -n 16000 /tmp/soloist-run/soloist.log", timeout=15.0)
    except STATION_ERRORS:
        log = ""
    plays, seen = parse_plays(log)
    if year:
        start = datetime.datetime(year, 1, 1, tzinfo=jt.TZ).timestamp()
        end = datetime.datetime(year + 1, 1, 1, tzinfo=jt.TZ).timestamp()
    else:
        start = time.time() - 30 * 86400
        end = time.time() + 60

    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(HISTORY_FILE, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    db = sqlite3.connect(HISTORY_FILE, timeout=5.0)
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS plays (
                uri TEXT, started INTEGER, title TEXT, artist TEXT, seconds INTEGER, PRIMARY KEY (uri, started)
            )""")
            db.executemany("""INSERT INTO plays VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(uri, started) DO UPDATE SET seconds = MAX(plays.seconds, excluded.seconds)""", plays)
            db.execute("DELETE FROM plays WHERE started < ?", (time.time() - 730 * 86400,))
            ranks = "COUNT(*) DESC, SUM(seconds) DESC, MAX(started) DESC" if year else "MAX(started) DESC"
            rows = db.execute(f"""SELECT uri, title, artist FROM plays WHERE started >= ? AND started < ?
                GROUP BY uri, title, artist ORDER BY {ranks} LIMIT 50""", (start, end)).fetchall()
            if not year:
                favorites = db.execute("""SELECT uri, title, artist FROM (
                    SELECT uri, title, artist, SUM(COUNT(*)) OVER (PARTITION BY artist) AS artist_plays,
                        ROW_NUMBER() OVER (PARTITION BY artist ORDER BY COUNT(*) DESC, MAX(started) DESC) AS song_rank
                    FROM plays WHERE started >= ? AND started < ? GROUP BY uri, title, artist
                ) WHERE song_rank = 1 ORDER BY artist_plays DESC LIMIT 2""", (start, end)).fetchall()
                rows = list(dict.fromkeys(rows[:1] + favorites + rows[1:]))
            seen.update((_name(title), _name(artist)) for _, title, artist in rows)
    finally:
        db.close()
    return rows, seen


def _deadline_timeout(deadline: float, maximum: float = 60.0) -> float:
    remaining = deadline - time.monotonic()
    if remaining < 0.1:
        raise TimeoutError("music selection deadline")
    return min(maximum, remaining)


def _deezer(path: str, deadline: float, **params) -> dict:
    query = urllib.parse.urlencode(params)
    with urllib.request.urlopen(f"https://api.deezer.com{path}?{query}", timeout=_deadline_timeout(deadline)) as response:
        result = json.load(response)
    if result.get("error"):
        raise OSError("Deezer catalog unavailable")
    return result


_TITLE_NOISE = re.compile(
    r"\s*(?:\((?:feat\.?|ft\.?|with|radio edit|single version|album version|remaster(?:ed)?[^)]*|from [^)]*|official [^)]*|bonus track)\b[^)]*\)"
    r"|\[(?:feat\.?|ft\.?|with|remaster(?:ed)?[^\]]*|from [^\]]*)\b[^\]]*\]"
    r"|\s+-\s+(?:radio edit|single version|album version|remaster(?:ed)?.*|from .*|bonus track|official .*))$",
    re.I,
)
_ARTIST_SPLIT = re.compile(r"\s*(?:,|&|\bfeat\.?\b|\bft\.?\b|\bwith\b|\bx\b)\s*", re.I)


def _base_title(value: str) -> str:
    cleaned = (value or "").strip()
    while True:
        updated = _TITLE_NOISE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return _name(cleaned)


def _artist_matches(target: str, item_artists: list[dict]) -> bool:
    want = _name(target)
    if not want:
        return False
    primary = _name(_ARTIST_SPLIT.split(target.strip())[0])
    names = [_name(a.get("name") or "") for a in item_artists or [] if a.get("name")]
    return want in names or (bool(primary) and primary in names)


def _deezer_artist_id(artist: str, title: str, deadline: float) -> int | None:
    cache_key = ("deezer_artist_id", _name(artist))
    cached = jt._cache_get(cache_key, 86400)
    if cached is not None:
        return cached or None
    try:
        if title:
            hits = _deezer("/search", deadline, q=f'artist:"{artist}" track:"{title}"', limit=8).get("data", [])
            artists = [hit["artist"] for hit in hits if _base_title(hit.get("title") or "") == _base_title(title) and hit.get("artist")]
            exact = [a for a in artists if _name(a["name"]) == _name(artist)]
            if not exact and len({a["id"] for a in artists}) == 1:
                exact = artists
        else:
            exact = []
        if not exact:
            hits = _deezer("/search/artist", deadline, q=artist, limit=8).get("data", [])
            exact = [a for a in hits if _name(a["name"]) == _name(artist)]
        if not exact:
            jt._cache_set(cache_key, 0)
            return None
        return jt._cache_set(cache_key, int(exact[0]["id"]))
    except (TimeoutError, *NETWORK_ERRORS):
        return None


def _artist_radio(seed: tuple[str, str], deadline: float) -> list[dict]:
    title, artist = seed
    cache_key = ("spotify_mix_radio", _name(artist))
    cached = jt._cache_get(cache_key, 120)
    if cached is not None:
        return cached
    try:
        artist_id = _deezer_artist_id(artist, title, deadline)
        if not artist_id:
            return []
        tracks = _deezer(f"/artist/{artist_id}/radio", deadline, limit=18).get("data", [])
        return jt._cache_set(cache_key, tracks)
    except (TimeoutError, *NETWORK_ERRORS):
        return []


def _tempo(track: dict, deadline: float) -> float:
    cache_key = ("spotify_mix_tempo", track["id"])
    cached = jt._cache_get(cache_key, 86400)
    if cached is not None:
        return cached
    try:
        bpm = float(_deezer(f"/track/{int(track['id'])}", deadline).get("bpm") or 0)
        return jt._cache_set(cache_key, bpm)
    except (TimeoutError, *NETWORK_ERRORS):
        return 0


def _deezer_related_artists(artist: str, title: str, deadline: float, limit: int = 12) -> list[dict]:
    cache_key = ("deezer_related_artists", _name(artist))
    cached = jt._cache_get(cache_key, 6 * 3600)
    if cached is not None:
        return cached
    artist_id = _deezer_artist_id(artist, title, deadline)
    if not artist_id:
        return []
    try:
        data = _deezer(f"/artist/{artist_id}/related", deadline, limit=limit).get("data", [])
        items = [{"id": int(a["id"]), "name": a["name"]} for a in data if a.get("id") and a.get("name")]
        return jt._cache_set(cache_key, items)
    except (TimeoutError, *NETWORK_ERRORS):
        return []


def _deezer_artist_top(artist_id: int, deadline: float, limit: int = 6) -> list[dict]:
    cache_key = ("deezer_artist_top", artist_id)
    cached = jt._cache_get(cache_key, 6 * 3600)
    if cached is not None:
        return cached
    try:
        tracks = _deezer(f"/artist/{artist_id}/top", deadline, limit=limit).get("data", [])
        return jt._cache_set(cache_key, tracks)
    except (TimeoutError, *NETWORK_ERRORS):
        return []


def discover_related_tracks(
    seed_artists: list[tuple[str, str]],
    known_artists: set[str],
    seen: set[tuple[str, str]],
    deadline: float,
    *,
    prefer_new_artists: bool = True,
    limit: int = 24,
) -> list[dict]:
    """Mine Deezer related artists + their top tracks + artist radio for genuine discovery."""
    if not seed_artists:
        return []
    seeds = seed_artists[:4]
    with ThreadPoolExecutor(max_workers=8) as pool:
        related_futures = [pool.submit(_deezer_related_artists, artist, title, deadline, 12) for title, artist in seeds]
        radio_futures = [pool.submit(_artist_radio, (title, artist), deadline) for title, artist in seeds]
        related_lists = [f.result() for f in related_futures]
        radio_lists = [f.result() for f in radio_futures]

        # Interleave related artists across seeds; prefer artists the user has never listened to.
        related_pool = []
        seen_rel = set()
        for pos in range(max((len(lst) for lst in related_lists), default=0)):
            for lst in related_lists:
                if pos >= len(lst):
                    continue
                item = lst[pos]
                key = _name(item["name"])
                if key and key not in seen_rel:
                    seen_rel.add(key)
                    related_pool.append(item)
        if prefer_new_artists:
            related_pool.sort(key=lambda a: _name(a["name"]) in known_artists)

        top_targets = related_pool[:8]
        top_lists = list(pool.map(lambda a: _deezer_artist_top(a["id"], deadline, 5), top_targets))

    candidates = {}
    per_artist = {}
    def add_track(track):
        artist_name = (track.get("artist") or {}).get("name") or ""
        title_name = track.get("title") or ""
        a_norm, t_norm = _name(artist_name), _name(title_name)
        if not a_norm or not t_norm or (t_norm, a_norm) in seen or (_base_title(title_name), a_norm) in seen:
            return
        if per_artist.get(a_norm, 0) >= 2:
            return
        if (t_norm, a_norm) not in candidates:
            candidates[(t_norm, a_norm)] = {"id": track.get("id"), "title": title_name, "artist": {"name": artist_name}}
            per_artist[a_norm] = per_artist.get(a_norm, 0) + 1

    # Round-robin across related artists' top tracks first, then radio tracks.
    for pos in range(max((len(lst) for lst in top_lists), default=0)):
        for lst in top_lists:
            if pos < len(lst):
                add_track(lst[pos])
    for pos in range(max((len(lst) for lst in radio_lists), default=0)):
        for lst in radio_lists:
            if pos < len(lst):
                add_track(lst[pos])

    ordered = list(candidates.values())
    if prefer_new_artists:
        ordered.sort(key=lambda t: _name(t["artist"]["name"]) in known_artists)
    return ordered[:limit]


def _normalize_release_date(value: str | None) -> str:
    if not value or not isinstance(value, str):
        return ""
    if len(value) == 4 and value.isdigit():
        return f"{value}-01-01"
    if len(value) == 7 and value[4] == "-":
        return f"{value}-01"
    return value[:10]


def _match_spotify_info(track: dict, genre: str, token: str, deadline: float) -> tuple | None:
    title, artist = track["title"], track["artist"]["name"]
    key = ("spotify_mix_match_info", _name(title), _name(artist), genre)
    match = jt._cache_get(key, 300)
    if match is not None:
        return match or None
    title_query, artist_query = title.replace('"', ''), artist.replace('"', '')
    base_t = _base_title(title)
    primary_a = _ARTIST_SPLIT.split(artist_query)[0].strip() or artist_query
    queries = [f'track:"{title_query}" artist:"{artist_query}"']
    if genre:
        queries[0] += f' genre:"{genre}"'
    if not genre and (_name(title_query) != base_t or primary_a != artist_query):
        queries.append(f'{base_t} {primary_a}')
    elif not genre:
        queries.append(f'{title_query} {primary_a}')

    want_remix = "remix" in _name(title)
    want_exact = _name(title)
    best = None
    best_rank = (-1, -1, -1)
    for query in queries:
        try:
            items = jt._spotify_search(query, "track", token, timeout=_deadline_timeout(deadline))
        except (TimeoutError, *NETWORK_ERRORS):
            if best:
                break
            return None
        for item in items:
            uri = item.get("uri") or ""
            item_name = item.get("name") or ""
            if not (TRACK_URI.fullmatch(uri) and item.get("is_playable", True)):
                continue
            if not _artist_matches(artist, item.get("artists") or []):
                continue
            item_norm = _name(item_name)
            item_base = _base_title(item_name)
            exact_title = int(item_norm == want_exact)
            base_match = int(bool(base_t) and item_base == base_t)
            if not exact_title and not base_match:
                continue
            non_remix = int(want_remix or "remix" not in item_norm)
            rank = (exact_title, non_remix, base_match)
            if rank > best_rank:
                release_date = _normalize_release_date((item.get("album") or {}).get("release_date"))
                matched_artist = ((item.get("artists") or [{}])[0].get("name") or artist) if not any(
                    _name(a.get("name") or "") == _name(artist) for a in item.get("artists") or []
                ) else artist
                best = (uri, item_name, matched_artist, release_date)
                best_rank = rank
        if best and best_rank[0] == 1:
            break
    if best:
        return jt._cache_set(key, best)
    jt._cache_set(key, ())
    return None


def _match_spotify(track: dict, genre: str, token: str, deadline: float) -> tuple | None:
    info = _match_spotify_info(track, genre, token, deadline)
    return info[:3] if info else None


def discover_fresh_tracks(
    seed_artists: list[tuple[str, str]],
    genres: list[str],
    known_artists: set[str],
    seen: set[tuple[str, str]],
    cutoff_date: str,
    token: str,
    deadline: float,
    *,
    russian: bool = False,
    limit: int = 12,
) -> list[tuple[str, str, str, str]]:
    """Find real recent releases in Spotify with verified album.release_date >= cutoff_date."""
    year = cutoff_date[:4]
    artist_names = []
    for _, artist in seed_artists[:4]:
        if artist and _name(artist) not in {_name(a) for a in artist_names}:
            artist_names.append(artist)

    # Expand with Deezer related artists so fresh releases include brand-new adjacent artists too.
    with ThreadPoolExecutor(max_workers=6) as pool:
        rel_futures = [pool.submit(_deezer_related_artists, artist, title, deadline, 8) for title, artist in seed_artists[:3]]
        for fut in rel_futures:
            try:
                for rel in fut.result():
                    if _name(rel["name"]) not in {_name(a) for a in artist_names}:
                        artist_names.append(rel["name"])
            except Exception:
                pass

    # Prioritize new related artists + top taste artists.
    new_rel = [a for a in artist_names if _name(a) not in known_artists][:6]
    known_seed = [a for a in artist_names if _name(a) in known_artists][:4]
    search_artists = new_rel + known_seed

    artist_queries = []
    for artist in search_artists:
        clean_a = artist.replace('"', "")
        artist_queries.append((f'artist:"{clean_a}" year:{year}', artist))
    genre_queries = []
    for genre in genres[:3]:
        clean_g = " ".join(re.findall(r"[\w-]+", genre[:40]))
        if clean_g:
            genre_queries.append((f'year:{year} genre:"{clean_g}"', None))
    if russian:
        genre_queries.append((f'year:{year} русская музыка', None))
    if not artist_queries and not genre_queries:
        genre_queries.append((f'year:{year}', None))

    soundtrack_re = re.compile(r"\b(?:soundtrack|motion picture|from [\"“]|ost\b)", re.I)

    def run_search(pair):
        q, expected_artist = pair
        try:
            items = jt._spotify_search(q, "track", token, timeout=_deadline_timeout(deadline))
        except (TimeoutError, *NETWORK_ERRORS):
            return []
        found = []
        for item in items:
            uri = item.get("uri") or ""
            title = item.get("name") or ""
            artists = [a.get("name") or "" for a in item.get("artists") or [] if a.get("name")]
            if not (title and artists and TRACK_URI.fullmatch(uri) and item.get("is_playable", True)):
                continue
            if expected_artist and not _artist_matches(expected_artist, item.get("artists") or []):
                continue
            if not expected_artist and soundtrack_re.search(title):
                continue
            rel_date = _normalize_release_date((item.get("album") or {}).get("release_date"))
            if not rel_date:
                continue
            if russian and not re.search("[а-яё]", title + " " + artists[0], re.I):
                continue
            found.append((uri, title, artists[0], rel_date, bool(expected_artist)))
        return found

    raw_tracks = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for batch in pool.map(run_search, artist_queries[:10]):
            raw_tracks.extend(batch)
        artist_hits = {(_name(a)) for _, _, a, d, _ in raw_tracks if d >= cutoff_date}
        if len(artist_hits) < 6 and genre_queries:
            for batch in pool.map(run_search, genre_queries[:4]):
                raw_tracks.extend(batch)

    deduped = {}
    for uri, title, artist, rel_date, artist_anchored in raw_tracks:
        a_norm, t_norm = _name(artist), _name(title)
        if (t_norm, a_norm) in seen or (_base_title(title), a_norm) in seen:
            continue
        prev = deduped.get(a_norm)
        rank = (rel_date >= cutoff_date, artist_anchored, rel_date)
        if prev is None or rank > prev[0]:
            deduped[a_norm] = (rank, (uri, title, artist, rel_date))

    ordered = sorted(
        deduped.values(),
        key=lambda item: (item[0][0], item[0][1], _name(item[1][2]) not in known_artists, item[0][2]),
        reverse=True,
    )
    return [track for _, track in ordered[:limit]]


def _artist_tracks(artist, genre, token, deadline, quiet=False):
    """Use Spotify directly when radio or cross-catalog matching misses."""
    query = 'artist:"' + artist.replace('"', '') + '"'
    if quiet:
        query += " acoustic"
    if genre:
        query += f' genre:"{genre}"'
    try:
        items = jt._spotify_search(query, "track", token, timeout=_deadline_timeout(deadline))
    except NETWORK_ERRORS:
        return []
    tracks = []
    for item in items:
        uri, title = item.get("uri") or "", item.get("name") or ""
        if quiet and not QUIET_VERSION.search(title):
            continue
        if (title and TRACK_URI.fullmatch(uri) and item.get("is_playable", True)
                and any(_name(a.get("name") or "") == _name(artist) for a in item.get("artists") or [])):
            tracks.append((uri, title, artist))
    return tracks


def _history_mix(rows, quiet=False):
    # The first row is the most recent play. Never replay it or recent selections.
    recent = set(jt._cache_get("spotify_mix_recent_choices", 2 * 3600) or ())
    chosen = {}
    if not rows:
        return []
    recent.add(tuple(map(_name, rows[0][1:])))
    for uri, title, artist in rows[1:]:
        if quiet and not QUIET_VERSION.search(title):
            continue
        if TRACK_URI.fullmatch(uri) and (_name(title), _name(artist)) not in recent:
            chosen.setdefault(_name(artist), (uri, title, artist))
            if len(chosen) == 3:
                break
    return list(chosen.values())


def _genre_tracks(genre: str, mood: str | None, token: str, deadline: float, played: set) -> list[tuple]:
    """Search Spotify directly by genre when station history has another style."""
    queries = [f'genre:"{genre}"', genre]
    if mood == "calm":
        queries = [f'genre:"{genre}" acoustic', f'genre:"{genre}"', f"{genre} acoustic", genre]
    chosen = {}
    used = set(played)
    for query in queries:
        try:
            items = jt._spotify_search(query, "track", token, timeout=_deadline_timeout(deadline))
        except (TimeoutError, *NETWORK_ERRORS):
            break
        for item in items:
            uri, title = item.get("uri") or "", item.get("name") or ""
            artists = [a.get("name") or "" for a in item.get("artists") or [] if a.get("name")]
            artist = artists[0] if artists else ""
            key = (_name(title), _name(artist))
            if (title and artist and TRACK_URI.fullmatch(uri) and item.get("is_playable", True)
                    and key not in used and _name(artist) not in chosen):
                chosen[_name(artist)] = (uri, title, artist)
                used.add(key)
                if len(chosen) >= 3:
                    return list(chosen.values())
    return list(chosen.values())


def _recommend(rows: list[tuple], seen: set[tuple], intent: dict, deadline: float) -> list[tuple]:
    seeds = {}
    mood = intent.get("mood")
    seed_count = 8 if mood == "calm" else 4
    reference = intent.get("reference_artist")
    has_reference = isinstance(reference, str) and bool(reference.strip())
    if has_reference:
        for part in re.split(r"\s*(?:,|;|&|\bи\b|\band\b)\s*", reference.strip()):
            part = part.strip()[:100]
            if part:
                seeds[_name(part)] = ("", part)
            if len(seeds) == 4:
                break
    else:
        for _, title, artist in rows:
            seeds.setdefault(_name(artist), (title, artist))
            if len(seeds) == seed_count:
                break
    if not seeds:
        return []

    genre = intent.get("genre")
    genre = " ".join(re.findall(r"[\w-]+", genre[:55])) if isinstance(genre, str) else ""
    # Authenticate before opening multiple catalog connections over the VPN.
    try:
        access_token = jt._spotify_web_token(_deadline_timeout(deadline))
    except urllib.error.HTTPError:
        raise
    except OSError:
        access_token = jt._spotify_web_token(_deadline_timeout(deadline))

    played = seen | set(jt._cache_get("spotify_mix_recent_choices", 2 * 3600) or ())
    with ThreadPoolExecutor(max_workers=8) as pool:
        direct = []
        if mood in (None, "any", "") or (mood == "calm" and not genre):
            artists = list(seeds.values())
            # Spread acoustic searches across recent and older artists from the station.
            sample = artists[::2] if mood == "calm" else artists[:3]
            direct = [pool.submit(_artist_tracks, artist, genre, access_token, deadline, mood == "calm")
                      for _, artist in sample]
        radios = list(pool.map(lambda seed: _artist_radio(seed, deadline), seeds.values()))
        candidates = {}
        for position in range(max(map(len, radios), default=0)):
            for radio in radios:
                if position >= len(radio):
                    continue
                track = radio[position]
                artist = _name((track.get("artist") or {}).get("name") or "")
                title = _name(track.get("title") or "")
                if artist and title and track.get("id") and (title, artist) not in played:
                    candidates.setdefault((title, artist), track)
        # Prefer new artists, and sample across the radio sources before resolving Spotify recordings.
        ordered = sorted(candidates.values(), key=lambda t: _name(t["artist"]["name"]) in seeds)[:24]
        sampled = ordered
        if mood in ("upbeat", "calm"):
            quiet = [track for track in ordered if QUIET_VERSION.search(track["title"])]
            unmarked = [track for track in ordered if not QUIET_VERSION.search(track["title"])]
            if mood == "upbeat":
                timed = zip(unmarked, pool.map(lambda track: _tempo(track, deadline), unmarked))
                timed = [(t, bpm) for t, bpm in timed if 110 <= bpm <= 160]
                ordered = [t for t, bpm in sorted(timed, key=lambda pair: abs(pair[1] - 127))]
            else:
                sample = unmarked[:12]
                timed = zip(sample, pool.map(lambda track: _tempo(track, deadline), sample))
                ordered = quiet + [t for t, bpm in timed if 55 <= bpm <= 108]
        # A slow ballad can register double-time BPM. For an upbeat mix, also require an energetic catalog genre.
        genres = (genre,) if genre else ("dance", "rock", "electronic") if mood == "upbeat" else ("",)
        tracks = {}
        for match_genre in genres:
            matches = pool.map(lambda track: _match_spotify(track, match_genre, access_token, deadline), ordered[:12])
            for match in matches:
                if match:
                    tracks.setdefault(match[0], match)
            if len(tracks) >= 3:
                break
        if has_reference and genre and len(tracks) < 3:
            for match in pool.map(lambda track: _match_spotify(track, "", access_token, deadline), ordered[:12]):
                if match:
                    tracks.setdefault(match[0], match)
                if len(tracks) >= 3:
                    break
        if mood == "calm" and not genre and not tracks:
            for quiet_genre in ("acoustic", "ambient"):
                for match in pool.map(lambda track: _match_spotify(track, quiet_genre, access_token, deadline), sampled[:12]):
                    if match:
                        tracks.setdefault(match[0], match)
                if tracks:
                    break
        if len(tracks) < 3:
            used = played | {(_name(t), _name(a)) for _, t, a in tracks.values()}
            for future in direct:
                for uri, title, artist in future.result():
                    key = (_name(title), _name(artist))
                    if uri not in tracks and key not in used:
                        tracks[uri] = (uri, title, artist)
                        used.add(key)
                        break
        if not tracks and genre and not has_reference:
            used = played | {(_name(t), _name(a)) for _, t, a in tracks.values()}
            for uri, title, artist in _genre_tracks(genre, mood, access_token, deadline, played):
                key = (_name(title), _name(artist))
                if uri not in tracks and key not in used:
                    tracks[uri] = (uri, title, artist)
                    used.add(key)
                    if len(tracks) >= 3:
                        break
    return list(tracks.values())[:3]


def _playing_track(now: dict, uri: str, title: str, artist: str) -> bool:
    return jt._spotify_target_playing(now, uri, "track", title, [artist])


def play_mix(intent: dict, deadline: float, trace=None) -> str:
    def reply(outcome, text):
        if trace is not None:
            trace["outcome"] = outcome
        return text

    year = None
    if intent.get("mode") == "top":
        year = intent.get("top_year", datetime.datetime.now(jt.TZ).year)
        if type(year) is not int or not 1900 <= year < 9999:
            return reply("clarification", "За какой год включить твой топ?")
    try:
        rows, seen = _history(year)
    except (OSError, sqlite3.Error):
        return reply("history_error", "Не получилось прочитать историю музыки на колонке.")
    if not rows and year:
        return reply("no_history", f"В истории колонки не нашёл прослушиваний за {year} год.")

    catalog_failed = False
    from_history = bool(year)
    try:
        remaining = deadline - time.monotonic()
        reserve = 12.0 if remaining > 20.0 else 3.0
        search_until = deadline - reserve
        if year:
            tracks = rows[:3]
        else:
            eff_intent = dict(intent)
            if not rows and not eff_intent.get("reference_artist") and not eff_intent.get("genre"):
                mood_val = eff_intent.get("mood")
                eff_intent["genre"] = "ambient" if mood_val == "calm" else ("electronic" if mood_val == "upbeat" else "indie")
            tracks = _recommend(rows, seen, eff_intent, search_until)
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        print(f"[spotify-mix] catalog error: {type(error).__name__}", flush=True)
        tracks = []
        catalog_failed = True
    if (not tracks and not year and not intent.get("new_only") and not intent.get("reference_artist") and not intent.get("genre")
            and intent.get("mood") in (None, "", "any", "calm") and deadline - time.monotonic() >= 3):
        tracks = _history_mix(rows, quiet=intent.get("mood") == "calm")
        from_history = bool(tracks)
        if tracks and trace is not None:
            trace["fallback"] = "history_catalog_error" if catalog_failed else "history_no_matches"
    if not tracks and catalog_failed:
        return reply("catalog_error", "Не удалось получить подборку из музыкального каталога.")
    if not tracks:
        return reply("no_tracks", "Не нашёл в Spotify похожих треков под этот запрос.")

    return play_tracks(tracks, deadline, trace, from_history=from_history)


def play_tracks(tracks, deadline, trace, *, from_history=False, cancelled=lambda: False):
    def reply(outcome, text):
        if trace is not None:
            trace["outcome"] = outcome
        return text

    if cancelled():
        return reply("superseded", "Отменил подборку.")
    cancel_followups()
    uri, title, artist = tracks[0]
    if not TRACK_URI.fullmatch(uri):
        return reply("invalid_track", "Не нашёл запись в Spotify.")
    # A missing status sample is not evidence that Soloist needs activation.
    state = jt._spotify_state(deadline, maximum=10.0)
    if cancelled():
        return reply("superseded", "Отменил подборку.")
    if state.get("is_active") is False:
        try:
            jt._station_soloist("activate", timeout=_deadline_timeout(deadline))
        except STATION_ERRORS as error:
            kind = jt._soloist_error_kind(error)
            if kind in jt.SOLOIST_ISSUE_CODES:
                issue = jt.set_spotify_issue(kind)
                if trace is not None:
                    trace["play_error"] = kind
                print(f"[spotify-mix] soloist issue ({kind}) during activate", flush=True)
                return reply(kind, issue["message"])
            if trace is not None:
                trace["activation_error"] = type(error).__name__
    if cancelled():
        return reply("superseded", "Отменил подборку.")
    try:
        jt._station_soloist(f"play {uri}", timeout=_deadline_timeout(deadline))
    except STATION_ERRORS as error:
        kind = jt._soloist_error_kind(error)
        if kind in jt.SOLOIST_ISSUE_CODES:
            issue = jt.set_spotify_issue(kind)
            if trace is not None:
                trace["play_error"] = kind
                if isinstance(error, subprocess.CalledProcessError):
                    trace["exit_code"] = error.returncode
            print(f"[spotify-mix] soloist issue ({kind}) during play", flush=True)
            return reply(kind, issue["message"])
        if trace is not None:
            trace["play_error"] = type(error).__name__
            if isinstance(error, subprocess.CalledProcessError):
                trace["exit_code"] = error.returncode
        # A timed-out SSH command may already have reached the player.
        if isinstance(error, subprocess.CalledProcessError) and error.returncode != 255:
            return reply("command_error", "Нашёл музыку, но колонка отклонила запуск.")
    if cancelled():
        return reply("superseded", "Отменил подборку.")
    outcome = jt._verify_spotify_target(deadline, uri, "track", title, [artist], cancelled=cancelled)
    if outcome == "superseded" or cancelled():
        return reply("superseded", "Отменил подборку.")
    if outcome == "buffering":
        return reply(outcome, f"Spotify ещё загружает «{title}» — {artist}.")
    if outcome != "confirmed":
        return reply(outcome, "Отправил подборку в Spotify, но колонка не подтвердила запуск.")

    jt.clear_spotify_issue(mark_ready=True)
    _remember(tracks[0])
    remaining = [track for track in tracks[1:6] if TRACK_URI.fullmatch(track[0])]
    if trace is not None:
        trace["planned_next"] = len(remaining)
    if remaining and not cancelled():
        _schedule(tracks[0], remaining, cancelled)
    intro = "По истории колонки включил" if from_history else "Включил"
    return reply("confirmed", f"{intro} «{title}» — {artist}.")


def recent_recommended(days: int = 14) -> tuple[set[tuple[str, str]], list[str]]:
    """Load recently recommended tracks (persistent across restarts) and last-24h artists."""
    seen = set(jt._cache_get("spotify_mix_recent_choices", 2 * 3600) or ())
    recent_artists = []
    if not HISTORY_FILE.exists():
        return seen, recent_artists
    cutoff = int(time.time() - days * 86400)
    artist_cutoff = int(time.time() - 24 * 3600)
    try:
        db = sqlite3.connect(HISTORY_FILE, timeout=3.0)
        try:
            db.execute("""CREATE TABLE IF NOT EXISTS mix_recommended (
                uri TEXT PRIMARY KEY, title TEXT, artist TEXT, recommended_at INTEGER
            )""")
            rows = db.execute(
                "SELECT title, artist, recommended_at FROM mix_recommended WHERE recommended_at >= ? ORDER BY recommended_at DESC",
                (cutoff,),
            ).fetchall()
            for title, artist, ts in rows:
                a_norm, t_norm = _name(artist), _name(title)
                if a_norm and t_norm:
                    seen.add((t_norm, a_norm))
                    seen.add((_base_title(title), a_norm))
                    if ts >= artist_cutoff and artist not in recent_artists:
                        recent_artists.append(artist)
        finally:
            db.close()
    except (OSError, sqlite3.Error):
        pass
    return seen, recent_artists


def _remember(track):
    recent = jt._cache_get("spotify_mix_recent_choices", 2 * 3600) or []
    jt._cache_set("spotify_mix_recent_choices", (recent + [(_name(track[1]), _name(track[2]))])[-50:])
    if not HISTORY_FILE.exists():
        return
    try:
        db = sqlite3.connect(HISTORY_FILE, timeout=3.0)
        try:
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS mix_recommended (
                    uri TEXT PRIMARY KEY, title TEXT, artist TEXT, recommended_at INTEGER
                )""")
                db.execute(
                    "INSERT INTO mix_recommended VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(uri) DO UPDATE SET recommended_at = excluded.recommended_at",
                    (track[0], track[1], track[2], int(time.time())),
                )
                db.execute("DELETE FROM mix_recommended WHERE recommended_at < ?", (int(time.time() - 30 * 86400),))
        finally:
            db.close()
    except (OSError, sqlite3.Error):
        pass


# Soloist keeps its manual queue across play <uri>. Keep automatic continuations on the Mac.
_follow_lock = threading.Lock()
_follow_stop = threading.Event()


def cancel_followups():
    with _follow_lock:
        _follow_stop.set()


def _schedule(current, remaining, cancelled):
    global _follow_stop
    with _follow_lock:
        if cancelled():
            return
        _follow_stop.set()
        _follow_stop = threading.Event()
        stop = _follow_stop
    threading.Thread(target=_continue_mix, args=(current, remaining, stop, cancelled),
                     daemon=True, name="spotify-continuation").start()


def _continue_mix(current, remaining, stop, cancelled):
    for following in remaining:
        while not stop.is_set() and not cancelled():
            state = jt._spotify_state(time.monotonic()+10, maximum=10.0)
            if not _playing_track(state, *current):
                return
            duration = (((state.get("item") or {}).get("decorations") or {}).get("playback") or {}).get("duration_ms")
            position = (state.get("position") or {}).get("position_ms")
            if not isinstance(duration, int) or not isinstance(position, int) or duration <= position:
                return
            left = (duration-position)/1000
            if left > 2:
                if stop.wait(min(45, left-1.8)):
                    return
                continue
            try:
                # Explicitly queued songs and manual changes always win.
                queue = jt._station_soloist("queue 1", timeout=10.0)
                if "[queue]" in queue:
                    return
                state = jt._spotify_state(time.monotonic()+10, maximum=10.0)
                position = (state.get("position") or {}).get("position_ms")
                if (not _playing_track(state, *current) or not isinstance(position, int)
                        or not 0 < duration-position <= 2000):
                    return
                if stop.wait(max(0, (duration-position)/1000-0.35)) or cancelled():
                    return
                jt._station_soloist(f"play {following[0]}", timeout=15.0)
            except STATION_ERRORS:
                return
            status = jt._verify_spotify_target(time.monotonic()+30, following[0], "track", following[1], [following[2]], cancelled=cancelled)
            if status != "confirmed":
                return
            _remember(following)
            current = following
            break
        else:
            return
