import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from musicmatch import app
from musicmatch.app import AlreadyRunning, _acquire_instance_lock, read_color_cache, write_color_cache
from musicmatch.config import Config
from musicmatch.logo import menu_bar_icon
from musicmatch.spotify_client import NowPlaying


class SongBrightnessTests(unittest.TestCase):
    def setUp(self):
        self.engine = object.__new__(app.MusicMatch)
        self.engine.cfg = Config(brightness=35)
        self.engine.lights = mock.Mock()
        self.engine._settings_lock = threading.Lock()
        self.engine._current_key = None
        self.engine._song_key = None
        self.engine._song_seen_at = 0.0
        self.engine._color_cache = {}
        self.engine._cache_generation = 0
        self.engine._save_color_cache = mock.Mock()
        self.engine._remember = mock.Mock()
        self.engine._prefetch_upcoming = mock.Mock()
        self.engine.on_track = None
        self.engine._rate_limited_until = 0.0
        self.engine._paused = False
        self.engine._last_active = 0.0
        self.engine._idle_applied = True
        self.song = NowPlaying('track', 'first', 'Song', 'Artist', 'Album',
                               'https://example/cover', 'Player', True, 10000)

    def test_spotify_quota_waits_without_freezing_for_hours(self):
        from spotipy.exceptions import SpotifyException

        self.engine.cfg = replace(self.engine.cfg, poll_interval=5.0)
        exc = SpotifyException(429, -1, "Too many requests", headers={"Retry-After": "32000"})
        sleep_for, backoff = self.engine._handle_spotify_error(exc, 5)
        self.assertEqual(sleep_for, app.RATE_LIMIT_CHECK_SECONDS)
        self.assertEqual(backoff, 5.0)
        self.assertGreater(self.engine._rate_limited_until, time.monotonic() + 1000)
        self.engine.spotify = mock.Mock()
        with mock.patch.object(self.engine, "_reload_config"), \
             mock.patch.object(self.engine, "_reload_color_cache"):
            self.assertEqual(self.engine.tick(), app.RATE_LIMIT_CHECK_SECONDS)
            self.engine.spotify.now_playing.assert_not_called()

    def test_playing_poll_uses_track_end_lead_without_sub_three_second_spam(self):
        self.engine.cfg = replace(self.engine.cfg, poll_interval=5.0, sync_enabled=True)
        self.engine.spotify = mock.Mock()
        self.engine._on_playing = mock.Mock()
        self.engine._song_key = (self.song.kind, self.song.item_id)
        self.engine._song_seen_at = time.monotonic() - app.NEW_SONG_WINDOW_SECONDS - 1
        cases = (
            (120_000, 5.0),  # far from end → normal poll
            (8_000, 5.0),    # 8s left → still a full poll
            (6_000, 3.0),    # wake ~3s before end
            (800, 3.0),      # inside the lead window → floor at 3s, not 0.5s
        )
        with mock.patch.object(self.engine, "_reload_config"), \
             mock.patch.object(self.engine, "_reload_color_cache"):
            for remaining_ms, expected in cases:
                with self.subTest(remaining_ms=remaining_ms):
                    self.engine.spotify.now_playing.return_value = replace(
                        self.song, remaining_ms=remaining_ms)
                    self.assertEqual(self.engine.tick(), expected)

    def _start_polling_engine(self):
        self.engine.cfg = replace(self.engine.cfg, poll_interval=5.0, sync_enabled=True)
        self.engine.spotify = mock.Mock()
        self.engine._on_playing = mock.Mock()
        self.engine._reload_config = mock.Mock()
        self.engine._reload_color_cache = mock.Mock()

    def test_new_song_polls_each_second_during_window_then_normal_interval(self):
        self._start_polling_engine()
        self.engine.spotify.now_playing.return_value = replace(self.song, remaining_ms=120_000)
        clock = [100.0]
        with mock.patch.object(app.time, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(self.engine.tick(), 1.0)
            for offset in (1.0, 2.0, 3.0, 4.0):
                clock[0] = 100.0 + offset
                self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 105.0
            self.assertEqual(self.engine.tick(), 5.0)

    def test_skip_inside_window_restarts_it(self):
        self._start_polling_engine()
        first = replace(self.song, item_id="first", remaining_ms=120_000)
        second = replace(self.song, item_id="second", remaining_ms=120_000)
        self.engine.spotify.now_playing.return_value = first
        clock = [100.0]
        with mock.patch.object(app.time, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 103.0
            self.engine.spotify.now_playing.return_value = second
            self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 107.9
            self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 108.0
            self.assertEqual(self.engine.tick(), 5.0)

    def test_settings_change_resetting_current_key_does_not_restart_window(self):
        self._start_polling_engine()
        self.engine.spotify.now_playing.return_value = replace(self.song, remaining_ms=120_000)
        clock = [100.0]
        with mock.patch.object(app.time, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(self.engine.tick(), 1.0)
            self.engine._current_key = "current"
            self.engine.update_settings(replace(self.engine.cfg, min_saturation=0.99))
            self.assertIsNone(self.engine._current_key)
            clock[0] = 104.0
            self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 105.0
            self.assertEqual(self.engine.tick(), 5.0)

    def test_pausing_and_resuming_same_song_does_not_restart_window(self):
        self._start_polling_engine()
        playing = replace(self.song, remaining_ms=120_000)
        self.engine.spotify.now_playing.return_value = playing
        clock = [100.0]
        with mock.patch.object(app.time, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 101.0
            self.engine.spotify.now_playing.return_value = replace(playing, is_playing=False)
            self.assertEqual(self.engine.tick(), 5.0)
            clock[0] = 102.0
            self.engine.spotify.now_playing.return_value = playing
            self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 103.0
            self.engine.cfg = replace(self.engine.cfg, sync_enabled=False)
            self.assertEqual(self.engine.tick(), 5.0)
            clock[0] = 104.0
            self.engine.cfg = replace(self.engine.cfg, sync_enabled=True)
            self.assertEqual(self.engine.tick(), 1.0)
            clock[0] = 105.0
            self.assertEqual(self.engine.tick(), 5.0)

    def test_tick_after_idle_gap_restores_level_and_resends_song(self):
        self._start_polling_engine()
        del self.engine._on_playing
        self.engine.cfg = replace(self.engine.cfg, idle_after=60)
        self.engine.spotify.now_playing.return_value = replace(self.song, remaining_ms=120_000)
        self.engine._current_key = app.cache_key(self.song)
        self.engine._song_key = (self.song.kind, self.song.item_id)
        self.engine._song_seen_at = 100.0
        self.engine._last_active = 100.0
        clock = [110.0]
        with mock.patch.object(app, "compute_color", return_value=((255, 90, 0), "test")), \
             mock.patch.object(app.time, "monotonic", side_effect=lambda: clock[0]):
            self.engine.tick()
            self.engine.lights.restore_brightness.assert_not_called()
            self.engine.lights.set_color.assert_not_called()
            self.assertEqual(self.engine._current_key, app.cache_key(self.song))
            clock[0] = 170.0
            self.engine.tick()
        self.engine.lights.restore_brightness.assert_called_once()
        self.engine.lights.set_color.assert_called_once_with((89, 31, 0), preserve_brightness=True)

    def test_no_music_polls_slower_after_a_break(self):
        self._start_polling_engine()
        self.engine.spotify.now_playing.return_value = None
        self.engine._last_active = 100.0
        clock = [105.0]
        with mock.patch.object(app.time, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(self.engine.tick(), 5.0)
            clock[0] = 110.0
            self.assertEqual(self.engine.tick(), 10.0)
            self.engine.spotify.now_playing.return_value = replace(self.song, remaining_ms=120_000)
            self.assertEqual(self.engine.tick(), 1.0)

    def test_next_poll_seconds_helpers(self):
        self.assertEqual(app.next_poll_seconds(None, 5.0), 5.0)
        self.assertEqual(app.next_poll_seconds(120_000, 5.0), 5.0)
        self.assertEqual(app.next_poll_seconds(6_000, 5.0), 3.0)
        self.assertEqual(app.next_poll_seconds(500, 5.0), 3.0)

    def test_new_and_cached_songs_preserve_live_brightness(self):
        color = (255, 90, 0)
        with mock.patch.object(app, 'compute_color', return_value=(color, 'test')) as compute:
            self.engine._on_playing(self.song)
            self.engine._color_cache[app.cache_key(self.song)] = (color, 'cached')
            self.engine._current_key = None
            self.engine._on_playing(replace(self.song, item_id='second'))
        compute.assert_called_once()
        self.assertEqual(self.engine.lights.set_color.call_args_list, [
            mock.call((89, 31, 0), preserve_brightness=True),
            mock.call((89, 31, 0), preserve_brightness=True),
        ])

    def test_explicit_brightness_change_applies_without_recolouring(self):
        self.engine._current_key = 'current'
        self.engine.update_settings(replace(self.engine.cfg, brightness=100))
        self.engine.lights.set_brightness.assert_called_once_with(100)
        self.engine.lights.set_color.assert_not_called()
        self.assertEqual(self.engine._current_key, 'current')
        self.assertEqual(self.engine.cfg.brightness, 100)

    def test_colour_boost_change_does_not_reset_brightness(self):
        self.engine.update_settings(replace(self.engine.cfg, min_saturation=1.0))
        self.engine.lights.set_brightness.assert_not_called()
        self.assertEqual(self.engine.cfg.brightness, 35)
        self.assertEqual(self.engine._cache_generation, 1)


class InstanceLockTests(unittest.TestCase):
    def test_second_sync_is_refused_until_first_stops(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            app, "INSTANCE_LOCK_PATH", Path(tmp) / "test.lock"
        ):
            first = _acquire_instance_lock()
            try:
                with self.assertRaises(AlreadyRunning):
                    _acquire_instance_lock()
            finally:
                first.close()
            _acquire_instance_lock().close()


class ColorCacheTests(unittest.TestCase):
    def test_round_trip_and_settings_mismatch(self):
        cfg = Config(color_mode="spotify", min_saturation=0.8, neutral_color=(255, 190, 120))
        other = Config(color_mode="vibrant", min_saturation=0.8, neutral_color=(255, 190, 120))
        colors = {"https://example/cover": ((201, 40, 138), "Spotify background #c9288a")}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            app, "COLOR_CACHE_PATH", Path(tmp) / "colors.json"
        ):
            write_color_cache(cfg, colors)
            loaded, _ = read_color_cache(cfg)
            self.assertEqual(loaded, colors)
            self.assertEqual(read_color_cache(other)[0], {})


class LogoTests(unittest.TestCase):
    def test_menu_bar_icon_is_a_black_template_glyph(self):
        img = menu_bar_icon(44)
        self.assertEqual(img.size, (44, 44))
        self.assertGreater(img.getextrema()[3][1], 0)  # has some opaque pixels
        opaque = [px[:3] for px in img.getdata() if px[3] > 0]
        self.assertTrue(opaque)
        self.assertTrue(all(px == (0, 0, 0) for px in opaque))


if __name__ == "__main__":
    unittest.main()
