from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

import new_releases


@pytest.fixture(autouse=True)
def mock_sleep():
    with patch("time.sleep", return_value=None):
        yield


@pytest.fixture
def mock_sp():
    return MagicMock()


@pytest.fixture
def mock_logger():
    return MagicMock()


def test_get_followed_artists(mock_sp, mock_logger):
    mock_sp.current_user_followed_artists.return_value = {
        "artists": {"items": [{"name": "Artist 1"}], "next": "url"}
    }
    mock_sp.next.return_value = {"artists": {"items": [{"name": "Artist 2"}], "next": None}}

    artists = new_releases.get_followed_artists(mock_sp, mock_logger)
    assert len(artists) == 2
    assert artists[0]["name"] == "Artist 1"
    assert artists[1]["name"] == "Artist 2"


def test_get_followed_artists_empty(mock_sp, mock_logger):
    mock_sp.current_user_followed_artists.return_value = None
    artists = new_releases.get_followed_artists(mock_sp, mock_logger)
    assert artists == []

    mock_sp.current_user_followed_artists.return_value = {}
    artists = new_releases.get_followed_artists(mock_sp, mock_logger)
    assert artists == []


def test_get_followed_artists_none_next(mock_sp, mock_logger):
    mock_sp.current_user_followed_artists.return_value = {
        "artists": {"items": [{"name": "Artist 1"}], "next": "url"}
    }
    mock_sp.next.return_value = None

    artists = new_releases.get_followed_artists(mock_sp, mock_logger)
    assert len(artists) == 1
    assert artists[0]["name"] == "Artist 1"


def test_get_artist_new_releases(mock_sp):
    mock_sp.artist_albums.return_value = {
        "items": [
            {"name": "New Album", "release_date": "2026-01-27", "id": "a1"},
            {"name": "Old Album", "release_date": "2025-01-01", "id": "a2"},
            {"name": "Duplicate", "release_date": "2026-01-27", "id": "a1"},
            {"name": "Invalid Date", "release_date": "invalid", "id": "a3"},
            {"name": "No ID", "release_date": "2026-01-27", "id": ""},
        ]
    }
    since_date = datetime(2026, 1, 20)

    releases = new_releases.get_artist_new_releases(mock_sp, "artist_id", since_date)
    assert len(releases) == 1
    assert releases[0]["name"] == "New Album"


def test_get_artist_new_releases_date_formats(mock_sp):
    mock_sp.artist_albums.return_value = {
        "items": [
            {"name": "Year Only", "release_date": "2026", "id": "a1"},
            {"name": "Year-Month", "release_date": "2026-01", "id": "a2"},
        ]
    }
    since_date = datetime(2026, 1, 1)
    releases = new_releases.get_artist_new_releases(mock_sp, "artist_id", since_date)
    assert len(releases) == 2


def test_parse_release_date():
    assert new_releases.parse_release_date("2026") == datetime(2026, 1, 1)
    assert new_releases.parse_release_date("2026-05") == datetime(2026, 5, 1)
    assert new_releases.parse_release_date("2026-05-15") == datetime(2026, 5, 15)
    assert new_releases.parse_release_date("") is None
    assert new_releases.parse_release_date(None) is None
    assert new_releases.parse_release_date("invalid-date") is None


def test_get_artist_new_releases_pagination(mock_sp):
    mock_sp.artist_albums.return_value = {
        "items": [{"name": "Page 1 Album", "release_date": "2026-01-27", "id": "a1"}],
        "next": "url_to_page_2",
    }
    mock_sp.next.return_value = {
        "items": [{"name": "Page 2 Single", "release_date": "2026-01-25", "id": "a2"}],
        "next": None,
    }
    since_date = datetime(2026, 1, 20)

    releases = new_releases.get_artist_new_releases(mock_sp, "artist_id", since_date)
    assert len(releases) == 2
    assert releases[0]["name"] == "Page 1 Album"
    assert releases[1]["name"] == "Page 2 Single"


def test_get_saved_tracks(mock_sp, mock_logger):
    mock_sp.current_user_saved_tracks.return_value = {
        "items": [{"track": {"id": "t1"}}, {"track": None}],
        "next": "url",
    }
    mock_sp.next.return_value = {"items": [{"track": {"id": "t2"}}], "next": None}
    track_ids = new_releases.get_saved_tracks(mock_sp, mock_logger)
    assert track_ids == {"t1", "t2"}


def test_create_or_get_playlist_exists(mock_sp, mock_logger):
    mock_sp.current_user.return_value = {"id": "user_id"}
    mock_sp.current_user_playlists.return_value = {
        "items": [{"name": "The News", "id": "playlist_id"}]
    }

    pid = new_releases.create_or_get_playlist(mock_sp, "The News", mock_logger)
    assert pid == "playlist_id"
    mock_sp.user_playlist_create.assert_not_called()


def test_create_or_get_playlist_new(mock_sp, mock_logger):
    mock_sp.current_user.return_value = {"id": "user_id"}
    mock_sp.current_user_playlists.return_value = {"items": []}
    mock_sp.user_playlist_create.return_value = {"id": "new_id"}

    pid = new_releases.create_or_get_playlist(mock_sp, "The News", mock_logger)
    assert pid == "new_id"
    mock_sp.user_playlist_create.assert_called_with(
        "user_id", "The News", public=False, description="New releases from artists I follow"
    )


def test_get_playlist_tracks(mock_sp, mock_logger):
    mock_sp.playlist_tracks.return_value = {
        "items": [{"track": {"id": "t1"}}, {"track": None}],
        "next": "url",
    }
    mock_sp.next.return_value = {"items": [{"track": {"id": "t2"}}], "next": None}
    track_ids = new_releases.get_playlist_tracks(mock_sp, "pid", mock_logger)
    assert track_ids == {"t1", "t2"}


def test_get_playlist_tracks_empty(mock_sp, mock_logger):
    mock_sp.playlist_tracks.side_effect = Exception("API Error")
    track_ids = new_releases.get_playlist_tracks(mock_sp, "pid", mock_logger)
    assert len(track_ids) == 0


def test_get_all_library_tracks(mock_sp, mock_logger):
    with (
        patch("new_releases.get_saved_tracks") as mock_saved,
        patch("new_releases.get_playlist_tracks") as mock_playlist,
    ):
        mock_saved.return_value = {"t1"}
        mock_playlist.return_value = {"t2"}

        # With source playlist IDs
        all_tracks = new_releases.get_all_library_tracks(mock_sp, "p1,p2", mock_logger)
        assert all_tracks == {"t1", "t2"}
        assert mock_playlist.call_count == 2

        # Without source playlist IDs
        all_tracks_empty = new_releases.get_all_library_tracks(mock_sp, "", mock_logger)
        assert all_tracks_empty == {"t1"}


def test_get_album_tracks(mock_sp):
    mock_sp.album_tracks.return_value = {"items": [{"id": "t1"}], "next": "url"}
    mock_sp.next.return_value = {"items": [{"id": "t2"}], "next": None}
    track_ids = new_releases.get_album_tracks(mock_sp, "aid")
    assert track_ids == ["t1", "t2"]


def test_main_with_new_tracks(mock_sp, mock_logger):
    with (
        patch(
            "new_releases.get_followed_artists",
            return_value=[{"name": "A1", "id": "aid1"}, {"name": "A2", "id": "aid2"}],
        ),
        patch("new_releases.get_all_library_tracks", return_value=set()),
        patch("new_releases.create_or_get_playlist", return_value="pid"),
        patch("new_releases.get_playlist_tracks", return_value=set()),
        patch(
            "new_releases.get_artist_new_releases",
            side_effect=[
                [{"id": "alb1", "name": "Album 1", "release_date": "2026-01-28"}],
                [
                    {"id": "alb1", "name": "Album 1", "release_date": "2026-01-28"}
                ],  # Duplicate album skipped
            ],
        ),
        patch("new_releases.get_album_tracks", return_value=["t1"]),
    ):
        new_releases.main(
            sp_client=mock_sp,
            custom_logger=mock_logger,
            source_playlist_ids="p1",
            lookback_hours_override=72,
        )
        mock_sp.playlist_add_items.assert_called_once_with("pid", ["t1"])


def test_main_no_new_tracks(mock_sp, mock_logger, monkeypatch):
    monkeypatch.delenv("LOOKBACK_HOURS", raising=False)
    with (
        patch("new_releases.get_followed_artists", return_value=[{"name": "A", "id": "aid"}]),
        patch("new_releases.get_all_library_tracks", return_value={"t1"}),
        patch("new_releases.create_or_get_playlist", return_value="pid"),
        patch("new_releases.get_playlist_tracks", return_value={"t1"}),
        patch(
            "new_releases.get_artist_new_releases",
            return_value=[{"id": "alb_id", "name": "Alb", "release_date": "2026-01-28"}],
        ),
        patch("new_releases.get_album_tracks", return_value=["t1"]),
    ):
        new_releases.main(sp_client=mock_sp, custom_logger=mock_logger)
        mock_sp.playlist_add_items.assert_not_called()


def _make_fixed_datetime(fixed_now: datetime) -> type[datetime]:
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is not None:
                return fixed_now.astimezone(tz)
            return fixed_now.replace(tzinfo=None)

    return FixedDatetime


@pytest.mark.parametrize(
    ("env_value", "override", "expected_since"),
    [
        (None, 72, datetime(2026, 11, 28, 0, 0, 0)),
        ("48", None, datetime(2026, 11, 29, 0, 0, 0)),
        (None, None, datetime(2026, 11, 30, 0, 0, 0)),
        ("", None, datetime(2026, 11, 30, 0, 0, 0)),
        ("48", 0, datetime(2026, 12, 1, 0, 0, 0)),
    ],
)
def test_main_lookback_hours_since_date(
    mock_sp, mock_logger, monkeypatch, env_value, override, expected_since
):
    if env_value is None:
        monkeypatch.delenv("LOOKBACK_HOURS", raising=False)
    else:
        monkeypatch.setenv("LOOKBACK_HOURS", env_value)

    fixed_dt = _make_fixed_datetime(
        datetime(2026, 12, 1, 14, 30, 45, tzinfo=ZoneInfo("America/New_York"))
    )
    with (
        patch("new_releases.datetime", fixed_dt),
        patch("new_releases.get_followed_artists", return_value=[{"name": "A1", "id": "aid1"}]),
        patch("new_releases.get_all_library_tracks", return_value=set()),
        patch("new_releases.create_or_get_playlist", return_value="pid"),
        patch("new_releases.get_playlist_tracks", return_value=set()),
        patch("new_releases.get_artist_new_releases", return_value=[]) as mock_releases,
    ):
        new_releases.main(
            sp_client=mock_sp,
            custom_logger=mock_logger,
            source_playlist_ids="",
            lookback_hours_override=override,
        )
        mock_releases.assert_called_once_with(mock_sp, "aid1", expected_since)
        assert mock_releases.call_args.args[2].tzinfo is None


def test_main_uses_eastern_time_across_midnight_boundary(mock_sp, mock_logger):
    # 11:10 PM CST on Nov 30 is 12:10 AM EST on Dec 1 -> 24h lookback should be Nov 30, not Nov 29
    fixed_dt = _make_fixed_datetime(
        datetime(2026, 11, 30, 23, 10, 0, tzinfo=ZoneInfo("America/Chicago"))
    )
    with (
        patch("new_releases.datetime", fixed_dt),
        patch("new_releases.get_followed_artists", return_value=[{"name": "A1", "id": "aid1"}]),
        patch("new_releases.get_all_library_tracks", return_value=set()),
        patch("new_releases.create_or_get_playlist", return_value="pid"),
        patch("new_releases.get_playlist_tracks", return_value=set()),
        patch("new_releases.get_artist_new_releases", return_value=[]) as mock_releases,
    ):
        new_releases.main(
            sp_client=mock_sp,
            custom_logger=mock_logger,
            source_playlist_ids="",
            lookback_hours_override=24,
        )
        mock_releases.assert_called_once_with(mock_sp, "aid1", datetime(2026, 11, 30, 0, 0, 0))
        assert mock_releases.call_args.args[2].tzinfo is None


def test_main_non_midnight_matches_cutoff_release_date(mock_sp, mock_logger):
    fixed_dt = _make_fixed_datetime(
        datetime(2026, 12, 1, 14, 30, 45, tzinfo=ZoneInfo("America/New_York"))
    )
    mock_sp.artist_albums.return_value = {
        "items": [
            {"id": "alb_today", "name": "Today", "release_date": "2026-12-01"},
            {"id": "alb_yesterday", "name": "Yesterday", "release_date": "2026-11-30"},
            {"id": "alb_older", "name": "Older", "release_date": "2026-11-29"},
        ],
        "next": None,
    }
    mock_sp.album_tracks.side_effect = lambda album_id, limit=50: {
        "items": [{"id": f"t_{album_id}"}],
        "next": None,
    }

    with (
        patch("new_releases.datetime", fixed_dt),
        patch("new_releases.get_followed_artists", return_value=[{"name": "A1", "id": "aid1"}]),
        patch("new_releases.get_all_library_tracks", return_value=set()),
        patch("new_releases.create_or_get_playlist", return_value="pid"),
        patch("new_releases.get_playlist_tracks", return_value=set()),
    ):
        new_releases.main(
            sp_client=mock_sp,
            custom_logger=mock_logger,
            source_playlist_ids="",
            lookback_hours_override=24,
        )

    mock_sp.playlist_add_items.assert_called_once()
    playlist_id, added_tracks = mock_sp.playlist_add_items.call_args.args
    assert playlist_id == "pid"
    assert set(added_tracks) == {"t_alb_today", "t_alb_yesterday"}


def test_main_negative_lookback_hours_raises(mock_sp, mock_logger):
    with pytest.raises(ValueError, match="non-negative"):
        new_releases.main(
            sp_client=mock_sp,
            custom_logger=mock_logger,
            lookback_hours_override=-1,
        )


def test_main_exception(mock_sp, mock_logger):
    with (
        patch("new_releases.get_followed_artists", side_effect=RuntimeError("Fatal error")),
        pytest.raises(RuntimeError),
    ):
        new_releases.main(sp_client=mock_sp, custom_logger=mock_logger)
