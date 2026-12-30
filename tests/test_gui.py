import colorsys
import queue
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageOps

from musicmatch import gui, updates, widgets
from musicmatch.config import Config


class ScrollingTests(unittest.TestCase):
    def setUp(self):
        self.frame = SimpleNamespace(
            canvas=mock.Mock(), content=mock.Mock(), _window=1,
            _wheel_remainder={"x": 0.0, "y": 0.0}, update_idletasks=mock.Mock(),
            _sync_job=None, after_idle=mock.Mock(return_value="idle-job"), _sync_content=mock.Mock(),
        )
        self.frame.canvas.xview.return_value = (0.0, 0.5)
        self.frame.canvas.yview.return_value = (0.0, 0.5)
        self.event = SimpleNamespace(
            widget=SimpleNamespace(master=self.frame), state=0, delta=-120, num=None,
        )

    def scroll(self, platform="win32"):
        with mock.patch.object(widgets.sys, "platform", platform):
            return widgets.ScrollableFrame._mousewheel(self.frame, self.event)

    def test_windows_mouse_wheel_scrolls_vertically(self):
        self.assertEqual(self.scroll(), "break")
        self.frame.canvas.yview_scroll.assert_called_once_with(3, "units")
        self.frame.canvas.xview_scroll.assert_not_called()

    def test_mac_trackpad_uses_small_native_deltas(self):
        self.event.delta = -2
        self.scroll("darwin")
        self.frame.canvas.yview_scroll.assert_called_once_with(2, "units")

    def test_high_resolution_windows_wheel_accumulates(self):
        self.event.delta = -15
        for _ in range(8):
            self.scroll()
        self.assertEqual(sum(call.args[0] for call in self.frame.canvas.yview_scroll.call_args_list), 3)
        self.assertEqual(self.frame._wheel_remainder["y"], 0)

    def test_shift_wheel_scrolls_horizontally(self):
        self.event.state = 1
        self.scroll()
        self.frame.canvas.xview_scroll.assert_called_once_with(3, "units")
        self.frame.canvas.yview_scroll.assert_not_called()

    def test_linux_wheel_buttons(self):
        for button, direction in ((4, -3), (5, 3)):
            self.event.num = button
            self.scroll("linux")
            self.frame.canvas.yview_scroll.assert_called_with(direction, "units")

    def test_wheel_does_not_intercept_other_windows(self):
        self.event.widget = SimpleNamespace(master=None)
        self.assertIsNone(self.scroll())
        self.frame.canvas.yview_scroll.assert_not_called()

    def test_wheel_does_not_scroll_when_content_fits(self):
        self.frame.canvas.yview.return_value = (0.0, 1.0)
        self.assertIsNone(self.scroll())
        self.frame.canvas.yview_scroll.assert_not_called()

    def test_scroll_region_preserves_content_in_small_window(self):
        self.frame.content.winfo_reqwidth.return_value = 744
        self.frame.content.winfo_reqheight.return_value = 950
        self.frame.canvas.winfo_width.return_value = 400
        self.frame.canvas.winfo_height.return_value = 300
        widgets.ScrollableFrame._sync_content(self.frame)
        self.frame.canvas.coords.assert_called_once_with(1, 0, 0)
        self.frame.canvas.configure.assert_called_once_with(scrollregion=(0, 0, 744, 950))

    def test_content_fills_larger_window(self):
        self.frame.content.winfo_reqwidth.return_value = 744
        self.frame.content.winfo_reqheight.return_value = 600
        self.frame.canvas.winfo_width.return_value = 1000
        self.frame.canvas.winfo_height.return_value = 800
        widgets.ScrollableFrame._sync_content(self.frame)
        self.frame.canvas.configure.assert_called_once_with(scrollregion=(0, 0, 1000, 800))
        self.frame.canvas.coords.assert_called_once_with(1, 128, 0)

    def test_scroll_region_updates_when_content_shrinks(self):
        self.frame.content.winfo_reqwidth.return_value = 744
        self.frame.content.winfo_reqheight.return_value = 950
        self.frame.canvas.winfo_width.return_value = 400
        self.frame.canvas.winfo_height.return_value = 300
        widgets.ScrollableFrame._sync_content(self.frame)
        self.frame.content.winfo_reqheight.return_value = 100
        widgets.ScrollableFrame._sync_content(self.frame)
        self.frame.canvas.configure.assert_called_with(scrollregion=(0, 0, 744, 300))
        self.frame.canvas.itemconfigure.assert_not_called()

    def test_initial_size_is_limited_to_available_screen(self):
        self.frame.content.winfo_reqwidth.return_value = 744
        self.frame.content.winfo_reqheight.return_value = 1200
        widgets.ScrollableFrame.fit_content(self.frame, max_width=900, max_height=700)
        self.frame.canvas.configure.assert_called_once_with(width=744, height=700)

    def test_nested_content_changes_schedule_one_bounds_update(self):
        event = SimpleNamespace(widget=SimpleNamespace(master=self.frame.content))
        widgets.ScrollableFrame._content_changed(self.frame, event)
        widgets.ScrollableFrame._content_changed(self.frame, event)
        self.frame.after_idle.assert_called_once_with(self.frame._sync_content)

    def test_other_windows_do_not_schedule_bounds_updates(self):
        event = SimpleNamespace(widget=SimpleNamespace(master=None))
        widgets.ScrollableFrame._content_changed(self.frame, event)
        self.frame.after_idle.assert_not_called()


class UpdateBannerTests(unittest.TestCase):
    def test_update_check_uses_worker_and_schedules_daily_check(self):
        application = mock.Mock()
        gui.App._check_updates(application)
        application.root.after.assert_called_once_with(
            updates.CHECK_INTERVAL_SECONDS * 1000, application._check_updates)
        work = application._background.call_args.args[0]
        update = updates.Update("1.0.4", "https://github.com/example")
        with mock.patch.object(updates, "check_for_update", return_value=update):
            work()
        application.events.put.assert_called_once_with(("update", update))

    def test_banner_is_above_scrollable_controls(self):
        application = mock.Mock()
        update = updates.Update("1.0.4", "https://github.com/example")
        gui.App._show_update(application, update)
        self.assertEqual(application._update, update)
        application.update_label.configure.assert_called_once_with(text="MusicMatch 1.0.4 is available.")
        application.update_banner.pack.assert_called_once_with(side="top", fill="x", before=application.body)

    def test_no_update_hides_banner(self):
        application = mock.Mock()
        gui.App._show_update(application, None)
        self.assertIsNone(application._update)
        application.update_banner.pack_forget.assert_called_once()

    def test_download_opens_browser_without_installing(self):
        update = updates.Update("1.0.4", "https://github.com/example")
        application = mock.Mock(_update=update)
        with mock.patch.object(gui.webbrowser, "open") as browser:
            gui.App._download_update(application)
        browser.assert_called_once_with(update.download_url)

    def test_download_does_nothing_without_an_update(self):
        with mock.patch.object(gui.webbrowser, "open") as browser:
            gui.App._download_update(mock.Mock(_update=None))
        browser.assert_not_called()

    def test_worker_event_updates_ui_on_main_thread(self):
        application = mock.Mock()
        update = updates.Update("1.0.4", "https://github.com/example")
        gui.App._handle(application, "update", update)
        application._show_update.assert_called_once_with(update)


class DiscoveryGuidanceTests(unittest.TestCase):
    def test_no_results_explains_vpn_and_mac_permissions(self):
        application = mock.Mock(cfg=Config())
        application._build_lights_card = mock.Mock()
        gui.App._lights_found(application, [], [])
        message = application._set_status.call_args.args[0]
        self.assertIn("VPN", message)
        self.assertIn("Local Network", message)
        self.assertIn("LAN Control", message)
        self.assertIn("guest Wi-Fi", message)
        self.assertIn("Private networks", message)

    def test_spotify_connect_rebuilds_first_run_settings_order(self):
        application = mock.Mock(_connecting_spotify=True, _first_run_order=True,
                                _settings_columns=1, _keys_open=False)
        gui.App._handle(application, "spotify", "Listener")
        application._build_settings.assert_called_once_with(1)
        self.assertFalse(application._connecting_spotify)

    def test_missing_lights_status_points_to_search(self):
        application = mock.Mock(cfg=Config())
        gui.App._test_lights(application)
        self.assertEqual(application._set_status.call_args.args[0], "No lights yet. Search for lights first.")

    def test_missing_keys_status_points_to_connect(self):
        application = mock.Mock(cfg=Config(spotify_client_id="", spotify_client_secret=""), _connecting_spotify=False,
                                client_id=mock.Mock(get=mock.Mock(return_value="")),
                                client_secret=mock.Mock(get=mock.Mock(return_value="")))
        application._settings_from_ui.return_value = Config(spotify_client_id="", spotify_client_secret="")
        application._loading = False
        application._save_job = None
        application._update_keys_button = mock.Mock()
        application.root = mock.Mock()
        gui.App._connect_spotify(application)
        application._set_status.assert_called_once_with(
            "Paste your Client ID and Client secret first, then click Connect.")

    def test_long_status_is_not_truncated(self):
        application = mock.Mock()
        message = "Network troubleshooting. " * 20
        gui.App._set_status(application, message)
        application.status.config.assert_called_once_with(text=message)


class BackgroundPollingTests(unittest.TestCase):
    def test_setup_state_does_not_crash_ui_polling(self):
        application = mock.Mock(_bg_running=True, _state_seen=None)
        state = {"status": "setup", "message": "No lights configured"}
        with mock.patch.object(gui.svc, "background_state", return_value=state):
            gui.App._poll_background(application)
        self.assertEqual(application._state_seen, ("setup", None, (), "No lights configured"))
        application._set_status.assert_called_once_with("No lights configured")
        application.hero.set_content.assert_called_once_with("Almost there", "No lights configured", "", None, None)

    def test_setup_message_changes_are_reflected(self):
        application = mock.Mock(_bg_running=True, _state_seen=("setup", None, (), "Old message"))
        with mock.patch.object(gui.svc, "background_state", return_value={"status": "setup", "message": "Connect Spotify"}):
            gui.App._poll_background(application)
        application.hero.set_content.assert_called_once_with("Almost there", "Connect Spotify", "", None, None)

    def test_paused_state_explains_sync_is_off(self):
        application = mock.Mock(_bg_running=True, _state_seen=None)
        with mock.patch.object(gui.svc, "background_state", return_value={"status": "paused"}):
            gui.App._poll_background(application)
        application.hero.set_content.assert_called_once_with(
            "Sync is off", "Your lights stay as they are", "", None, None)

    def test_stopped_state_points_to_connection(self):
        application = mock.Mock(_bg_running=False, _state_seen=None)
        with mock.patch.object(gui.svc, "background_state", return_value=None):
            gui.App._poll_background(application)
        application.hero.set_content.assert_called_once_with(
            "Background sync is stopped", "Start it under Connection to sync your lights", "", None, None)

    def test_event_loop_keeps_polling_after_setup_and_handles_scan_results(self):
        application = mock.Mock(_bg_running=True, _state_seen=None, _ticks=0)
        application.events = queue.Queue()
        application._handle.side_effect = lambda kind, data: gui.App._handle(application, kind, data)
        application.root.state.return_value = "normal"
        application._poll_background_if_changed.side_effect = lambda: gui.App._poll_background(application)
        state = {"status": "setup", "message": "No lights configured"}
        with mock.patch.object(gui.svc, "background_state", return_value=state):
            gui.App._drain_events(application)
            application.events.put(("lights", ([{"type": "wiz", "host": "192.168.1.20"}], [])))
            gui.App._drain_events(application)
        self.assertEqual(application.root.after.call_count, 2)
        self.assertEqual(application._handle.call_args.args[0], "lights")
        application._lights_found.assert_called_once_with([{"type": "wiz", "host": "192.168.1.20"}], [])


class ResponsiveLayoutTests(unittest.TestCase):
    def test_wide_screen_shares_width_between_stage_and_pane(self):
        self.assertEqual(gui.window_layout(1920, 1080, 1), (False, 691, 2))

    def test_ultrawide_screen_has_no_fixed_width_cap(self):
        self.assertEqual(gui.window_layout(3840, 1600, 1), (False, 1364, 2))

    def test_medium_window_uses_single_column(self):
        self.assertEqual(gui.window_layout(900, 700, 1), (False, 324, 1))

    def test_short_window_keeps_enough_room_for_stage_cover(self):
        self.assertEqual(gui.window_layout(1600, 520, 1), (False, 288, 2))

    def test_narrow_window_puts_stage_on_top(self):
        self.assertEqual(gui.window_layout(640, 800, 1), (True, 640, 1))

    def test_compact_threshold_scales_with_display_density(self):
        self.assertEqual(gui.window_layout(800, 700, 1.25), (True, 800, 1))
        self.assertEqual(gui.window_layout(1500, 900, 1.25), (False, 540, 2))


class ResizeSchedulingTests(unittest.TestCase):
    def test_resize_events_share_a_frame_without_postponing_it(self):
        application = mock.Mock(_layout_job=None)
        application.root.after.return_value = "frame"
        for _event in range(20):
            gui.App._queue_layout(application)
        application.root.after.assert_called_once_with(gui.RESIZE_FRAME_MS, application._resize_layout)
        application.root.after_cancel.assert_not_called()

    def test_layout_reads_latest_size_and_schedules_polish_separately(self):
        application = mock.Mock(s=1, _layout_job="job", _layout_size=None, _settings_columns=2)
        application.body.winfo_width.return_value = 1920
        application.body.winfo_height.return_value = 1080
        gui.App._resize_layout(application)
        application.hero.resize.assert_called_once_with(691, 1080, False)
        self.assertIsNone(application._layout_job)
        application.hero.finish_resize.assert_not_called()
        application._schedule_resize_finish.assert_called_once()
        application.viewport.canvas.itemconfigure.assert_called_once_with(
            application.viewport._window, width=1217)

    def test_compact_layout_puts_stage_on_top(self):
        application = mock.Mock(s=1, _layout_job=None, _layout_size=None, _settings_columns=1)
        application.body.winfo_width.return_value = 640
        application.body.winfo_height.return_value = 800
        gui.App._resize_layout(application)
        application.hero.resize.assert_called_once_with(640, 196, True)
        application.stage.grid_configure.assert_called_once_with(row=0, column=0, sticky="ew")
        application.right.grid_configure.assert_called_once_with(row=1, column=0, sticky="nsew")

    def test_changing_column_count_rebuilds_settings(self):
        application = mock.Mock(s=1, _layout_job=None, _layout_size=None, _settings_columns=1)
        application.body.winfo_width.return_value = 1920
        application.body.winfo_height.return_value = 1080
        gui.App._resize_layout(application)
        application._build_settings.assert_called_once_with(2)

    def test_polish_waits_for_resize_to_settle(self):
        application = mock.Mock(_layout_finish_job="old-finish")
        gui.App._schedule_resize_finish(application)
        application.root.after_cancel.assert_called_once_with("old-finish")
        application.root.after.assert_called_once_with(gui.RESIZE_SETTLE_MS, application._finish_resize)

    def test_unchanged_layout_does_not_repaint(self):
        layout = gui.window_layout(1920, 1080, 1)
        application = mock.Mock(s=1, _layout_size=(layout, 1920, 1080))
        application.body.winfo_width.return_value = 1920
        application.body.winfo_height.return_value = 1080
        gui.App._resize_layout(application)
        application.hero.resize.assert_not_called()
        application.root.after.assert_not_called()

    def test_finish_resize_asks_stage_for_high_quality_cover(self):
        application = mock.Mock(_layout_finish_job="finish")
        gui.App._finish_resize(application)
        self.assertIsNone(application._layout_finish_job)
        application.hero.finish_resize.assert_called_once_with()

    def test_maximized_window_keeps_foreground_polling_rate(self):
        application = mock.Mock(_ticks=0)
        application.events = queue.Queue()
        application.root.state.return_value = "zoomed"
        gui.App._drain_events(application)
        application.root.after.assert_called_once_with(gui.TICK_MS, application._drain_events)

    def test_left_anchored_content_does_not_jump_to_center_before_expanding(self):
        frame = mock.Mock(center_content=False, _window=1)
        frame.content.winfo_reqwidth.return_value = 744
        frame.content.winfo_reqheight.return_value = 600
        frame.canvas.winfo_width.return_value = 1920
        frame.canvas.winfo_height.return_value = 1080
        widgets.ScrollableFrame._sync_content(frame)
        frame.canvas.coords.assert_called_once_with(1, 0, 0)

    def test_stale_cover_from_old_track_is_ignored(self):
        old_cover = Image.new("RGB", (10, 10), "red")
        application = mock.Mock(_track_key="new", _cover=old_cover)
        gui.App._handle(application, "hero", ("old", Image.new("RGB", (10, 10), "blue")))
        application.hero.set_cover.assert_not_called()
        self.assertIs(application._cover, old_cover)

    def test_matching_cover_is_shown(self):
        cover = Image.new("RGB", (10, 10), "blue")
        application = mock.Mock(_track_key="track", _cover=None)
        gui.App._handle(application, "hero", ("track", cover))
        self.assertIs(application._cover, cover)
        application.hero.set_cover.assert_called_once_with(cover)

    def test_failed_cover_download_replaces_previous_with_placeholder(self):
        application = mock.Mock(_track_key="track", _cover=Image.new("RGB", (10, 10), "red"))
        gui.App._handle(application, "hero", ("track", None))
        self.assertIsNone(application._cover)
        application.hero.set_cover.assert_called_once_with(None)

    def test_show_track_does_not_redownload_when_only_colour_changed(self):
        application = mock.Mock(_track_key="track", _track_color=(1, 2, 3),
                                _cover=Image.new("RGB", (10, 10), "red"))
        state = {"title": "Song", "artist": "Artist", "album": "Album", "device": "",
                 "color": (4, 5, 6), "image_url": "track"}
        with mock.patch.object(gui.threading, "Thread") as thread:
            gui.App._show_track(application, state)
        thread.assert_not_called()
        application.hero.set_text.assert_called_once_with("Song", "Artist\nAlbum", "")
        application.hero.set_color.assert_called_once_with((4, 5, 6))

    def test_show_track_keeps_previous_cover_while_new_one_loads(self):
        previous = Image.new("RGB", (10, 10), "red")
        application = mock.Mock(_track_key="old", _track_color=(1, 2, 3), _cover=previous)
        state = {"title": "Song", "artist": "Artist", "album": "Album", "device": "Desk",
                 "color": (4, 5, 6), "image_url": "new"}
        with mock.patch.object(gui.threading, "Thread") as thread:
            gui.App._show_track(application, state)
        thread.assert_called_once()
        self.assertIs(application._cover, previous)
        application.hero.set_text.assert_called_once_with("Song", "Artist\nAlbum", "Playing on Desk")

    def test_cover_download_prefers_large_image_and_falls_back(self):
        application = mock.Mock()
        url = "https://i.scdn.co/image/ab67616d00001e02abc"
        image = mock.Mock()
        with mock.patch("musicmatch.color.fetch_image", side_effect=[OSError("no large"), b"small"]) as fetch, \
             mock.patch.object(gui.Image, "open", return_value=image):
            gui.App._fetch_cover(application, "key", url)
        self.assertEqual(fetch.call_args_list[0].args[0], url.replace("ab67616d00001e02", "ab67616d0000b273"))
        self.assertEqual(fetch.call_args_list[1].args[0], url)
        image.load.assert_called_once_with()
        application.events.put.assert_called_once_with(("hero", ("key", image)))


class ContrastAndColorTests(unittest.TestCase):
    def test_ink_for_contrast_at_least_4_5_on_200_varied_colours(self):
        colours = []
        for i in range(200):
            hue = (i * 0.61803398875) % 1.0
            if i % 2 == 0:
                sat = 0.30 + 0.70 * ((i // 2) % 7) / 6
                value = 0.08 + 0.17 * ((i // 2) % 5) / 4
            else:
                sat = 0.05 + 0.30 * ((i // 2) % 7) / 6
                value = 0.85 + 0.10 * ((i // 2) % 5) / 4
            r, g, b = colorsys.hsv_to_rgb(hue, sat, value)
            colours.append((round(r * 255), round(g * 255), round(b * 255)))
        for colour in colours:
            ink = widgets.ink_for(colour)
            self.assertIn(ink, ("#111111", "#ffffff"))
            self.assertGreaterEqual(widgets.contrast(ink, colour), 4.5, f"{colour} {ink}")

    def test_stage_color_dims_with_brightness(self):
        bright = widgets.stage_color((0, 149, 255), 100)
        dim = widgets.stage_color((0, 149, 255), 35)
        self.assertLess(widgets.luminance(dim), widgets.luminance(bright))
        self.assertNotEqual(bright, dim)

    def test_stage_color_falls_back_to_idle_for_missing_or_dark_light(self):
        self.assertEqual(widgets.stage_color(None, 100), widgets.STAGE_IDLE)
        self.assertEqual(widgets.stage_color((0, 0, 0), 100), widgets.STAGE_IDLE)
        self.assertEqual(widgets.stage_color((5, 7, 2), 80), widgets.STAGE_IDLE)


class HighDpiControlTests(unittest.TestCase):
    def test_toggle_uses_the_scale_passed_to_control(self):
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError:
            self.skipTest("no display")
        try:
            var = tk.BooleanVar(master=root, value=False)
            toggle = widgets.Toggle(root, 2, var)
            self.assertEqual(toggle.s, 2)
            self.assertEqual(toggle.pad, 6)
            toggle.destroy()
        finally:
            root.destroy()


class StageAndSliderTests(unittest.TestCase):
    class FakeFont:
        def __init__(self, char_width=8, linespace=20):
            self.char_width, self.linespace = char_width, linespace

        def measure(self, text):
            return len(text) * self.char_width

        def metrics(self, name):
            return self.linespace

    def make_stage(self):
        stage = object.__new__(widgets.Stage)
        stage.s = 1
        stage.W, stage.H = 360, 640
        stage._font_objs = {"title": self.FakeFont(8, 24), "body": self.FakeFont(8, 20),
                            "small": self.FakeFont(6, 18)}
        stage._title = "Midnight Harbor"
        stage._subtitle = "Artist\nAlbum"
        stage._device = "Playing on Living Room"
        stage._sync_text = "Sync lights with Spotify"
        stage.itemconfig = mock.Mock()
        stage.coords = mock.Mock()
        stage.slider = mock.Mock()
        stage.toggle = mock.Mock()
        stage._render_cover = mock.Mock()
        stage._title_id = 1
        stage._subtitle_id = 2
        stage._device_id = 3
        stage._bright_label_id = 4
        stage._value_id = 5
        stage._sync_label_id = 6
        return stage

    def test_wrap_text_limits_lines_and_ellipsizes_the_last(self):
        font = self.FakeFont(10, 20)
        lines = widgets.wrap_text("one two three four five six seven eight", font, 60, 3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("…"))
        self.assertEqual(widgets.fit_text("abcdefghij", font, 35), "ab…")

    def test_stage_tall_layout_places_cover_and_bottom_controls(self):
        stage = self.make_stage()
        widgets.Stage._layout_tall(stage, preview=False)
        self.assertEqual(stage._cover_rect, (28, 28, 304))
        stage.slider.place.assert_called_once()
        kwargs = stage.slider.place.call_args.kwargs
        self.assertEqual(kwargs["x"], 28)
        self.assertEqual(kwargs["width"], 304)
        stage.toggle.place.assert_called_once()
        stage._render_cover.assert_called_once_with(high=True)
        title_call = stage.coords.call_args_list[0]
        self.assertEqual(title_call.args, (1, 28, 352))

    def test_stage_compact_layout_hides_sync_label_and_fits_cover(self):
        stage = self.make_stage()
        stage.W, stage.H = 640, 196
        widgets.Stage._layout_compact(stage, preview=True)
        self.assertEqual(stage._cover_rect, (20, 20, 92))
        stage.itemconfig.assert_any_call(6, state="hidden")
        stage._render_cover.assert_called_once_with(high=False)

    def test_stage_cover_uses_preview_then_lanczos_and_caches_by_size(self):
        stage = object.__new__(widgets.Stage)
        stage._cover = Image.new("RGB", (100, 100), "red")
        stage._cover_rect = (5, 6, 50)
        stage._cover_photo = None
        stage._cover_key = None
        stage._placeholder_key = None
        stage._bg_hex = "#202020"
        stage._ink = "#ffffff"
        stage.coords = mock.Mock()
        stage.itemconfig = mock.Mock()
        stage._cover_id = 3
        real_fit = ImageOps.fit
        with mock.patch.object(widgets.ImageTk, "PhotoImage", side_effect=lambda image: image), \
             mock.patch.object(widgets.ImageOps, "fit", side_effect=real_fit) as fit:
            widgets.Stage._render_cover(stage, high=False)
            widgets.Stage._render_cover(stage, high=False)
            self.assertEqual(fit.call_count, 1)
            self.assertEqual(fit.call_args.args[2], Image.BILINEAR)
            self.assertEqual(stage._cover_photo.size, (50, 50))
            widgets.Stage._render_cover(stage, high=True)
            self.assertEqual(fit.call_count, 2)
            self.assertEqual(fit.call_args.args[2], Image.LANCZOS)
        stage.coords.assert_called_with(3, 5, 6)

    def test_stage_placeholder_is_redrawn_when_colour_changes(self):
        stage = object.__new__(widgets.Stage)
        stage._cover = None
        stage._cover_rect = (0, 0, 80)
        stage._cover_photo = None
        stage._cover_key = None
        stage._placeholder_key = None
        stage._bg_hex = "#202020"
        stage._ink = "#ffffff"
        stage.coords = mock.Mock()
        stage.itemconfig = mock.Mock()
        stage._cover_id = 3
        with mock.patch.object(widgets.ImageTk, "PhotoImage", side_effect=lambda image: image):
            widgets.Stage._render_cover(stage, high=True)
            first = stage._cover_photo
            stage._bg_hex = "#303030"
            widgets.Stage._render_cover(stage, high=True)
            second = stage._cover_photo
        self.assertEqual(first.size, (80, 80))
        self.assertIsNot(first, second)
        self.assertEqual(second.getpixel((0, 0))[:3], tuple(round(v) for v in widgets.mix("#303030", "#ffffff", 0.08)))

    def test_banner_preview_not_used_for_covers(self):
        self.assertFalse(hasattr(widgets, "resize_banner"))
        self.assertFalse(hasattr(widgets, "Hero"))
        self.assertFalse(hasattr(widgets, "Card"))

    def test_rounded_panels_reuse_only_small_corner_artwork(self):
        widgets._panel_corners.cache_clear()
        first = widgets.rounded_panel(344, 252, 12, widgets.BG)
        second = widgets.rounded_panel(1892, 252, 12, widgets.BG)
        self.assertEqual(widgets._panel_corners.cache_info().misses, 1)
        self.assertEqual(first.getpixel((0, 0))[3], 0)
        self.assertEqual(second.getpixel((1000, 100))[3], 255)

    def test_slider_endpoints_keep_knob_and_track_colors(self):
        for width in (344, 1892):
            for value in (0, 100):
                slider = SimpleNamespace(w=width, h=30, s=1, pad=3, knob_r=7, lo=0, hi=100,
                                         _ring=False, enabled=True, fg=widgets.TEXT, bg=widgets.BG,
                                         _img_id=1, itemconfig=mock.Mock(),
                                         _value=lambda v=value: v,
                                         _fg_color=lambda: widgets.TEXT)
                with mock.patch.object(widgets.ImageTk, "PhotoImage", side_effect=lambda image: image):
                    widgets.Slider.draw(slider)
                knob_x = 10 if value == 0 else width - 10
                self.assertEqual(slider._photo.getpixel((knob_x, 15))[:3],
                                 tuple(round(v) for v in widgets.to_rgb(widgets.TEXT)))
                track = slider._photo.getpixel((width // 2, 15))[:3]
                expected = (tuple(round(v) for v in widgets.mix(widgets.BG, widgets.TEXT, 0.28))
                            if value == 0 else tuple(round(v) for v in widgets.to_rgb(widgets.TEXT)))
                self.assertEqual(track, expected)

    def test_slider_stretches_when_configured(self):
        slider = SimpleNamespace(w=100, draw=mock.Mock())
        widgets.Slider._on_configure(slider, SimpleNamespace(width=250))
        self.assertEqual(slider.w, 250)
        slider.draw.assert_called_once()
        widgets.Slider._on_configure(slider, SimpleNamespace(width=250))
        slider.draw.assert_called_once()

    def test_slider_keyboard_changes_notify_and_debounce_release(self):
        slider = object.__new__(widgets.Slider)
        slider.lo, slider.hi, slider.step = 0, 100, 1
        slider.var = mock.Mock()
        slider.var.get.return_value = 20
        slider.on_change = mock.Mock()
        slider.on_release = mock.Mock()
        slider._key_release_job = None
        slider.after = mock.Mock(return_value="job")
        slider.after_cancel = mock.Mock()
        widgets.Slider._set_key_value(slider, 21)
        slider.var.set.assert_called_once_with(21)
        slider.on_change.assert_called_once_with(21)
        slider.after.assert_called_once_with(400, slider._key_released)
        slider.on_release.assert_not_called()
        slider.var.get.return_value = 21
        widgets.Slider._set_key_value(slider, 22)
        slider.after_cancel.assert_called_once_with("job")
        widgets.Slider._key_released(slider)
        slider.on_release.assert_called_once_with()

    def test_disabled_controls_ignore_clicks_and_keys(self):
        control = SimpleNamespace(enabled=False, focus_set=mock.Mock(), draw=mock.Mock())
        widgets.Control._mouse_press(control)
        control.focus_set.assert_not_called()
        control.draw.assert_not_called()
        toggle = SimpleNamespace(enabled=False, _activate=mock.Mock())
        widgets.Toggle._click(toggle)
        widgets.Toggle._key_toggle(toggle)
        toggle._activate.assert_not_called()
        well = SimpleNamespace(enabled=False, command=mock.Mock())
        widgets.ColorWell._click(well)
        widgets.ColorWell._key(well)
        well.command.assert_not_called()
        segmented = SimpleNamespace(enabled=False, _select=mock.Mock())
        widgets.Segmented._click(segmented, SimpleNamespace(x=10))
        segmented._select.assert_not_called()
        button = SimpleNamespace(enabled=False, pressed=True, hover=True, draw=mock.Mock(), command=mock.Mock())
        widgets.Button._release(button)
        button.command.assert_not_called()
        slider = SimpleNamespace(enabled=False, _set_from_pointer=mock.Mock())
        widgets.Slider._drag(slider, SimpleNamespace(x=10))
        slider._set_from_pointer.assert_not_called()

    def test_keyboard_focus_draws_ring_but_mouse_click_does_not(self):
        control = SimpleNamespace(enabled=True, _mouse=False, focused=False, _ring=False,
                                  draw=mock.Mock())
        widgets.Control._focus_in(control)
        self.assertTrue(control._ring)
        control = SimpleNamespace(enabled=True, _mouse=False, focused=False, _ring=False,
                                  draw=mock.Mock(), focus_set=mock.Mock())
        widgets.Control._mouse_press(control)
        self.assertFalse(control._ring)
        widgets.Control._focus_in(control)
        self.assertFalse(control._ring)
        widgets.Control._focus_out(control)
        self.assertFalse(control.focused)


if __name__ == "__main__":
    unittest.main()
