import contextlib
import logging
import random
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from functools import wraps
from os import getenv, makedirs
from os.path import join
from typing import Any

import pylast
from dotenv import load_dotenv

from utils.common import (
    get_artist_aliases,
    get_spotify_client,
    get_track_aliases,
    load_artist_aliases,
    load_track_aliases,
)

load_dotenv()

LASTFM_API_KEY = getenv("LASTFM_API_KEY") or ""
LASTFM_USERNAME = getenv("LASTFM_USERNAME") or ""
ARTIST_ALIASES = load_artist_aliases()
TRACK_ALIASES = load_track_aliases()

try:
    sp = get_spotify_client()
except Exception:
    sp = None

ERR_SPOTIFY_NOT_INITIALIZED = "Spotify client is not initialized."

network = pylast.LastFMNetwork(
    api_key=LASTFM_API_KEY,
    username=LASTFM_USERNAME,
)

date_format = "%Y-%m-%dT%H:%M:%SZ"
library_lock = threading.Lock()


class PrintAndLogHandler(logging.Handler):
    def emit(self, record):
        try:
            msg = self.format(record)
            print(msg)
        except UnicodeEncodeError:
            # Fallback to ascii if terminal doesn't support Unicode
            msg = self.format(record).encode("ascii", "replace").decode()
            print(msg)


# Create logs directory if it doesn't exist
LOGS_DIR = join("logs")
makedirs(LOGS_DIR, exist_ok=True)

# Configure logging with timestamp in filename
timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
log_file = join(LOGS_DIR, f"smart_playlists_{timestamp}.log")
formatter = logging.Formatter("%(message)s")

# File handler with unique filename and UTF-8 encoding
file_handler = logging.FileHandler(log_file, encoding="utf-8")
file_handler.setFormatter(formatter)

# Custom print handler
print_handler = PrintAndLogHandler()
print_handler.setFormatter(formatter)

# Setup logger
logger = logging.getLogger("smart_playlists")
logger.setLevel(logging.INFO)
logger.addHandler(file_handler)
logger.addHandler(print_handler)


def retry_on_rate_limit(max_retries: int = 3, initial_delay: float = 1.0):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            retries = 0
            while retries <= max_retries:
                try:
                    return func(*args, **kwargs)
                except pylast.WSError as e:
                    if str(e.status) == "29":  # Rate limit exceeded
                        retries += 1
                        if retries > max_retries:
                            logger.error(
                                f"Last.fm rate limit exceeded after {max_retries} retries."
                            )
                            raise
                        exponent = retries - 1
                        wait_time = initial_delay * 2**exponent
                        logger.warning(f"Last.fm rate limit exceeded. Retrying in {wait_time}s...")
                        time.sleep(wait_time)
                    else:
                        logger.exception(f"Last.fm API error: {e}")
                        raise
                except Exception as e:
                    logger.exception(f"Last.fm API error: {e}")
                    raise
            return None

        return wrapper

    return decorator


def get_all_playlist_tracks(playlist_id):
    if sp is None:
        raise RuntimeError(ERR_SPOTIFY_NOT_INITIALIZED)
    tracks = []
    offset = 0
    limit = 100
    while True:
        try:
            results = sp.playlist_tracks(playlist_id, offset=offset, limit=limit)
            if not results or not results.get("items"):
                break
            tracks.extend([item for item in results["items"] if item and item.get("track")])
            if not results.get("next"):
                break
            offset += limit
            # Removed time.sleep(0.1) as Spotipy handles retries/rate limits
        except Exception as e:
            logger.exception(f"Error fetching playlist tracks: {e}")
            break
    return tracks


def get_liked_songs():
    if sp is None:
        raise RuntimeError(ERR_SPOTIFY_NOT_INITIALIZED)
    liked_tracks = []
    offset = 0
    limit = 50
    while True:
        results = sp.current_user_saved_tracks(limit=limit, offset=offset)
        if not results or not results.get("items"):
            break
        liked_tracks.extend(
            [
                {"track": item["track"], "added_at": item["added_at"]}
                for item in results["items"]
                if item
            ]
        )
        offset += limit
        if len(liked_tracks) > 0 and len(liked_tracks) % 500 == 0:
            logger.info(f"Fetched {len(liked_tracks)} liked songs...")
    return liked_tracks


def update_recent_tracks_playlist(full_library, target_playlist_name):
    """Update Recently Added playlist based on pre-fetched library"""
    logger.info("\n" + "=" * 50)
    logger.info("UPDATING RECENT TRACKS PLAYLIST")
    logger.info("=" * 50)

    # Library is now passed in

    # 2. Filter for tracks added in last 30 days
    one_month_ago = datetime.now() - timedelta(days=30)
    logger.info(f"Filtering for tracks added since {one_month_ago.date()}")

    recent_tracks = [
        track
        for track in full_library.values()
        if track["added_at"] and track["added_at"] > one_month_ago
    ]

    # 3. Sort by added_at descending
    sorted_tracks = sorted(recent_tracks, key=lambda x: x["added_at"], reverse=True)
    recent_uris = [track["uri"] for track in sorted_tracks]

    # 4. Update the playlist
    create_or_update_playlist(target_playlist_name, recent_uris)


def _create_track_dict(track, added_at=None):
    """Create a standardized track dictionary"""
    if not track or not track.get("uri"):
        return None

    artist = track["artists"][0]["name"] if track.get("artists") else "Unknown"
    name = track.get("name", "Unknown")
    duration_ms = track.get("duration_ms", 0)

    dt_added_at = None
    if added_at:
        if isinstance(added_at, str):
            dt_added_at = datetime.strptime(added_at, date_format)
        else:
            dt_added_at = added_at

    return {
        "uri": track["uri"],
        "name": name,
        "artist": artist,
        "duration_ms": duration_ms,
        "added_at": dt_added_at,
        "key": f"{artist.lower()}|||{name.lower()}",
    }


def _update_library_with_track_item(all_tracks, item):
    """Update library map with a single track item, keeping the oldest added_at date"""
    if not item or not item.get("track"):
        return

    track_dict = _create_track_dict(item["track"], item.get("added_at"))
    if not track_dict:
        return

    uri = track_dict["uri"]
    new_date = track_dict["added_at"]

    with library_lock:
        if uri not in all_tracks:
            all_tracks[uri] = track_dict
            return

        # If it exists, check if the new date is older
        existing_date = all_tracks[uri].get("added_at")
        if new_date and (not existing_date or new_date < existing_date):
            all_tracks[uri]["added_at"] = new_date


def _add_liked_songs_to_library(all_tracks):
    """Add liked songs to the track library, keeping the oldest added_at date"""
    logger.info("Fetching liked songs...")
    liked = get_liked_songs()

    for item in liked:
        _update_library_with_track_item(all_tracks, item)

    logger.info(f"Unique tracks after Liked Songs: {len(all_tracks)}")


def _add_playlist_tracks_to_library(all_tracks, playlist_ids):
    """Add playlist tracks to the track library, keeping the oldest added_at date"""
    if sp is None:
        raise RuntimeError(ERR_SPOTIFY_NOT_INITIALIZED)
    for playlist_id in playlist_ids:
        try:
            playlist = sp.playlist(playlist_id)
            if not playlist:
                continue
            name = playlist.get("name", playlist_id)
            logger.info(f"Fetching tracks from: {name}")
            tracks = get_all_playlist_tracks(playlist_id)

            for item in tracks:
                _update_library_with_track_item(all_tracks, item)
        except Exception as e:
            logger.exception(f"Error processing playlist {playlist_id}: {e}")


def get_all_spotify_library_tracks(playlist_ids):
    """Get all unique tracks from Spotify library using parallel fetching"""
    logger.info("\n=== Building Spotify Library ===")
    start_time = time.time()

    # Pre-validate/refresh auth token before spinning up worker threads
    if sp and sp.auth_manager:
        try:
            token = sp.auth_manager.get_access_token(as_dict=False)
            if not token:
                raise RuntimeError("Failed to obtain a valid Spotify access token.")
        except Exception as e:
            logger.exception(
                f"Spotify authentication failed: {e}. "
                "Please check your credentials or run 'uv run utils/generate_auth.py' to authenticate."
            )
            raise
    elif sp is None:
        raise RuntimeError(ERR_SPOTIFY_NOT_INITIALIZED)

    all_tracks: dict[str, Any] = {}

    with ThreadPoolExecutor(max_workers=5) as executor:
        # Submit task for liked songs
        future_to_type = {executor.submit(_add_liked_songs_to_library, all_tracks): "liked_songs"}

        # Submit tasks for each playlist
        for playlist_id in playlist_ids:
            future_to_type[
                executor.submit(_add_playlist_tracks_to_library, all_tracks, [playlist_id])
            ] = f"playlist_{playlist_id}"

        for future in as_completed(future_to_type):
            task_type = future_to_type[future]
            try:
                future.result()
            except Exception as e:
                logger.exception(f"Task {task_type} generated an exception: {e}")

    elapsed = time.time() - start_time
    logger.info(f"\nTotal unique tracks in library: {len(all_tracks)}")
    logger.info(f"Library build completed in {format_elapsed_time(elapsed)}\n")
    return all_tracks


@retry_on_rate_limit()
def get_lastfm_track_playcount(artist, track, alias_map=None, track_alias_map=None):
    """Get playcount for a specific track from Last.fm, checking artist and track aliases."""
    if alias_map is None:
        alias_map = ARTIST_ALIASES
    if track_alias_map is None:
        track_alias_map = TRACK_ALIASES
    aliases = get_artist_aliases(artist, alias_map)
    track_aliases = get_track_aliases(track, track_alias_map)
    total_playcount = 0
    for a in aliases:
        for t in track_aliases:
            with contextlib.suppress(Exception):
                lastfm_track = network.get_track(a, t)
                playcount = lastfm_track.get_userplaycount()
                if playcount:
                    total_playcount += playcount
    return total_playcount


def _extract_lastfm_track_key(top_track: Any) -> str | None:
    """Extract normalized artist|||track key from a Last.fm TopItem."""
    item: Any = getattr(top_track, "item", None)
    if not item:
        return None

    artist_obj = getattr(item, "artist", None)
    artist_name = getattr(artist_obj, "name", None) if artist_obj else None
    track_title = getattr(item, "title", None)

    if not artist_name or not track_title:
        return None

    return f"{str(artist_name).lower()}|||{str(track_title).lower()}"


def _handle_lastfm_fetch_error(error: Exception) -> None:
    """Handle Last.fm bulk fetch errors."""
    if isinstance(error, pylast.WSError) and str(error.status) == "29":
        logger.warning("Rate limit hit during bulk fetch.")
    else:
        logger.exception(f"Error during bulk fetch: {error}")


def get_all_lastfm_playcounts():
    """Fetch all playcounts from Last.fm library in bulk using streaming API"""
    logger.info("=== Fetching all Last.fm playcounts in bulk ===")
    user = network.get_user(LASTFM_USERNAME or "")
    playcounts = {}

    try:
        # pylast v7.x provides a streaming generator that handles pagination automatically.
        # We iterate over this to get all tracks without manual page management.
        top_tracks = user.get_top_tracks(period=pylast.PERIOD_OVERALL, stream=True)

        for top_track in top_tracks:
            key = _extract_lastfm_track_key(top_track)
            if not key:
                continue

            # Since we could potentially get thousands of tracks, we only store the weight
            playcounts[key] = int(top_track.weight)

            if len(playcounts) % 500 == 0:
                logger.info(f"Cached {len(playcounts)} tracks...")

    except Exception as e:
        _handle_lastfm_fetch_error(e)

    logger.info(f"Successfully cached {len(playcounts)} tracks from Last.fm")
    return playcounts


def _calculate_track_playcount(artist, title, lastfm_library, alias_map, track_alias_map):
    """Calculate total playcount across artist and track aliases in Last.fm library."""
    aliases = get_artist_aliases(artist, alias_map)
    track_aliases = get_track_aliases(title, track_alias_map)
    playcount = 0
    found = False

    for a in aliases:
        for t in track_aliases:
            key = f"{a}|||{t}"
            if key in lastfm_library:
                playcount += lastfm_library[key]
                found = True

    return playcount, found


def match_spotify_with_lastfm(spotify_tracks, alias_map=None, track_alias_map=None):
    """Match Spotify tracks with Last.fm playcounts using bulk data, artist, and track aliases"""
    logger.info("=== Matching Spotify tracks with Last.fm scrobbles ===")

    effective_alias_map = ARTIST_ALIASES if alias_map is None else alias_map
    effective_track_alias_map = TRACK_ALIASES if track_alias_map is None else track_alias_map

    # Pre-fetch all Last.fm playcounts
    lastfm_library = get_all_lastfm_playcounts()

    matched_tracks = []
    total = len(spotify_tracks)
    missing_tracks = []

    for idx, (uri, track_data) in enumerate(spotify_tracks.items(), 1):
        playcount, found = _calculate_track_playcount(
            track_data["artist"],
            track_data["name"],
            lastfm_library,
            effective_alias_map,
            effective_track_alias_map,
        )

        if not found:
            # If not in top tracks, it might have 0 plays or be hard to match
            # We'll collect these for a second pass or just default to 0
            playcount = 0
            missing_tracks.append(track_data)

        matched_tracks.append(
            {
                "uri": uri,
                "name": track_data["name"],
                "artist": track_data["artist"],
                "duration_ms": track_data.get("duration_ms", 0),
                "playcount": playcount,
            }
        )

        if idx % 100 == 0:
            logger.info(f"Processed {idx}/{total} tracks...")

    logger.info(f"\nMatched {len(matched_tracks)} tracks with Last.fm data")
    if missing_tracks:
        logger.info(
            f"Note: {len(missing_tracks)} tracks were not found in Last.fm library (0 plays assumed)"
        )

    return matched_tracks


def create_or_update_playlist(playlist_name, track_uris):
    """Create or update a playlist with given tracks"""
    if sp is None:
        raise RuntimeError(ERR_SPOTIFY_NOT_INITIALIZED)

    playlists_resp = sp.current_user_playlists()
    playlists = playlists_resp.get("items", []) if playlists_resp else []
    target_playlist = next((p for p in playlists if p and p.get("name") == playlist_name), None)

    if target_playlist:
        playlist_id = target_playlist["id"]
        sp.playlist_replace_items(playlist_id, [])
    else:
        user = sp.current_user()
        if not user:
            raise RuntimeError("Failed to retrieve current Spotify user.")
        user_id = user["id"]
        created = sp.user_playlist_create(user_id, playlist_name, public=True)
        if not created:
            raise RuntimeError(f"Failed to create playlist '{playlist_name}'.")
        playlist_id = created["id"]

    if track_uris:
        batch_size = 100
        for i in range(0, len(track_uris), batch_size):
            batch = track_uris[i : i + batch_size]
            sp.playlist_add_items(playlist_id, batch)
        logger.info(f"Updated '{playlist_name}' with {len(track_uris)} tracks")
    else:
        logger.info(f"No tracks to add to '{playlist_name}'")


def update_playcount_playlists(spotify_library, top_playlist_name, bottom_playlist_name):
    """Create/update playlists using pre-fetched library"""
    logger.info("\n" + "=" * 50)
    logger.info("CREATING PLAYCOUNT-BASED PLAYLISTS")
    logger.info("=" * 50)

    # Library is now passed in
    matched_tracks = match_spotify_with_lastfm(spotify_library)

    # Filter tracks with at least 1 play
    played_tracks = [t for t in matched_tracks if t["playcount"]]

    # Sort by playcount descending for top 25
    top_25 = sorted(played_tracks, key=lambda x: x["playcount"], reverse=True)[:25]

    # Group and shuffle for bottom 25 variety (limited to <= 2 plays)
    playcount_groups = defaultdict(list)
    for track in played_tracks:
        if track["playcount"] <= 2:
            playcount_groups[track["playcount"]].append(track)

    bottom_tracks = []
    # Sort playcounts ascending
    for pc in sorted(playcount_groups.keys()):
        group = playcount_groups[pc]
        random.SystemRandom().shuffle(group)
        bottom_tracks.extend(group)
        if len(bottom_tracks) >= 25:
            break

    bottom_25 = bottom_tracks[:25]

    # Display and create top 25 playlist
    logger.info("\n=== Top 25 Most Played Tracks ===")
    for i, track in enumerate(top_25, 1):
        logger.info(f"{i}. {track['artist']} - {track['name']} ({track['playcount']} plays)")

    top_track_uris = [t["uri"] for t in top_25]
    create_or_update_playlist(top_playlist_name, top_track_uris)

    # Display and create bottom 25 playlist
    logger.info("\n=== Top 25 Least Played Tracks ===")
    for i, track in enumerate(bottom_25, 1):
        logger.info(f"{i}. {track['artist']} - {track['name']} ({track['playcount']} plays)")

    bottom_track_uris = [t["uri"] for t in bottom_25]
    create_or_update_playlist(bottom_playlist_name, bottom_track_uris)


def format_elapsed_time(seconds):
    """Format elapsed seconds into a human readable string"""
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    parts = []
    if hours > 0:
        parts.append(f"{int(hours)}h")
    if minutes > 0:
        parts.append(f"{int(minutes)}m")
    parts.append(f"{int(seconds)}s")
    return " ".join(parts)


def main():
    script_start = time.time()
    logger.info(f"Script started at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

    source_ids_env = getenv("SOURCE_PLAYLIST_IDS", "")
    SOURCE_PLAYLIST_IDS = [pid.strip() for pid in source_ids_env.split(",") if pid.strip()]
    TARGET_PLAYLIST_NAME = getenv("TARGET_PLAYLIST_NAME")
    TOP_25_PLAYLIST_NAME = getenv("TOP_25_PLAYLIST_NAME", "Top 25 Most Played")
    BOTTOM_25_PLAYLIST_NAME = getenv("BOTTOM_25_PLAYLIST_NAME", "Top 25 Least Played")

    # 1. Fetch library once
    lib_start = time.time()
    full_library = get_all_spotify_library_tracks(SOURCE_PLAYLIST_IDS)
    lib_time = time.time() - lib_start
    logger.info(f"\nLibrary fetch completed in {format_elapsed_time(lib_time)}")

    # 2. Update recent tracks playlist
    operation_start = time.time()
    update_recent_tracks_playlist(full_library, TARGET_PLAYLIST_NAME)
    operation_time = time.time() - operation_start
    logger.info(f"\nRecent tracks update completed in {format_elapsed_time(operation_time)}")

    # 3. Update playcount playlists
    operation_start = time.time()
    update_playcount_playlists(full_library, TOP_25_PLAYLIST_NAME, BOTTOM_25_PLAYLIST_NAME)
    operation_time = time.time() - operation_start
    logger.info(f"\nPlaycount update completed in {format_elapsed_time(operation_time)}")

    total_runtime = time.time() - script_start
    logger.info("\n" + "=" * 50)
    logger.info(f"Script completed at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info(f"Total runtime: {format_elapsed_time(total_runtime)}")
    logger.info("=" * 50)


if __name__ == "__main__":
    main()
