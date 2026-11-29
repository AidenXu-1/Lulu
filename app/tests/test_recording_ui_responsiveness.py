"""Exercise real Qt timers while a fake native recorder waits; no device access."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
from types import MethodType, SimpleNamespace
from threading import Event
import tempfile
import unittest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget
from src.ui.main_window import MainWindow


class RecordingWindow(QWidget):
    def closeEvent(self, event):
        if getattr(self, '_recording_busy', '') or getattr(self, '_mixed_pending_stop', False):
            MainWindow.closeEvent(self, event)
        else:
            event.accept()


class RecordingResponsivenessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / 'system.m4a'
        self.window = RecordingWindow();self.addCleanup(self.window.close)
        w = self.window
        for name in ('_run_recording_call', '_start_system_recording', '_stop_system_recording',
                     '_cancel_recording', '_toggle_record', '_on_rec_finished', '_reset_rec_ui',
                     '_set_recording_ui', '_friendly_system_recording_error', '_on_rec_failed',
                     '_finish_mixed_recording', '_fail_mixed_recording', '_clear_mixed_state'):
            setattr(w, name, MethodType(getattr(MainWindow, name), w))
        w._recording_path = lambda _: str(self.output)
        w._rec_started_label = '验收';w._system_rec_session = None
        w._mixed_rec_active = False;w._mixed_pending_stop = False
        w._rec_cancel_requested = False;w._rec_elapsed_timer = QTimer(w)
        self.snapshots = [];self.notices = [];self.added = []
        w._publish_extraction_state = lambda: self.snapshots.append(getattr(w, '_recording_busy', ''))
        w._toast = self.notices.append
        w._add_task = lambda *a: self.added.append(a)
        self.cancelled = []
        self.session = SimpleNamespace(cancel=lambda:self.cancelled.append(True), is_active=lambda:True)
        self.release = Event();self.started = []
        def start(_):
            self.started.append(self.release.wait(2))
            return self.session
        w._ensure_system_audio_backend = lambda: SimpleNamespace(start=start)

    def test_start_keeps_event_loop_responsive_and_repeated_click_does_not_start_twice(self):
        def interact():
            self.window._toggle_record()
            self.release.set()
        QTimer.singleShot(25, interact)
        self.window._start_system_recording()
        self.assertEqual(self.started, [True])
        self.assertIs(self.window._system_rec_session, self.session)
        self.assertTrue(self.window._rec_elapsed_timer.isActive())
        self.assertIn('正在准备录音', self.snapshots)
        self.window._rec_elapsed_timer.stop()

    def test_cancel_while_starting_disposes_session_without_claiming_recording(self):
        def cancel():
            self.window._cancel_recording();self.release.set()
        QTimer.singleShot(25, cancel)
        self.window._start_system_recording()
        self.assertEqual(self.started, [True]);self.assertEqual(self.cancelled, [True])
        self.assertIsNone(self.window._system_rec_session)
        self.assertFalse(self.window._rec_elapsed_timer.isActive())
        self.assertFalse(self.added)

    def test_cancel_while_saving_keeps_window_live_and_never_enqueues_output(self):
        self.output.write_bytes(b'qa-only-recording')
        completed = []
        def stop():
            completed.append(self.release.wait(2))
            return SimpleNamespace(output_path=self.output)
        self.session.stop = stop;self.window._system_rec_session = self.session
        QTimer.singleShot(25, lambda:(self.window._cancel_recording(), self.release.set()))
        self.window._stop_system_recording()
        self.assertEqual(completed, [True]);self.assertFalse(self.added)
        self.assertFalse(self.output.exists());self.assertIsNone(self.window._system_rec_session)

    def test_helper_ending_itself_settles_existing_recording_instead_of_leaving_timer_running(self):
        self.window._rec_active_source='system_audio'
        self.window._system_rec_session=SimpleNamespace(is_active=lambda:False)
        settled=[];self.window._stop_system_recording=lambda:settled.append(True)
        MainWindow._on_rec_elapsed_tick(self.window)
        self.assertEqual(settled,[True])

    def test_close_while_saving_preserves_the_file_and_queues_it_once(self):
        self.output.write_bytes(b'qa-only-recording')
        def stop():
            self.assertTrue(self.release.wait(3))
            return SimpleNamespace(output_path=self.output)
        self.session.stop = stop
        self.window._system_rec_session = self.session
        self.window.show()
        closes = []
        QTimer.singleShot(25, lambda:(closes.append(self.window.close()), self.release.set()))
        self.window._stop_system_recording()
        self.assertEqual(closes, [False])
        self.assertEqual([a[0] for a in self.added], [str(self.output)])
        self.assertEqual(self.output.read_bytes(), b'qa-only-recording')
        from PySide6.QtTest import QTest
        QTest.qWait(350)
        self.assertFalse(self.window.isVisible())

    def test_mixer_failure_preserves_both_tracks_and_names_them(self):
        w = self.window
        mic = self.output.with_name('mic.m4a')
        self.output.write_bytes(b'system')
        mic.write_bytes(b'microphone')
        w._mixed_rec_active = True
        w._mixed_mic_path, w._mixed_system_path = mic, self.output
        w._mixed_system_result = SimpleNamespace()
        w._mixed_output_path = self.output.with_name('mixed.m4a')
        w._analyze_recording_file = lambda _: {'is_silent':False}
        def fail(*args):
            raise OSError('fixture mix error')
        w._mix_recording_tracks = fail
        w._finish_mixed_recording(mic)
        self.assertEqual((self.output.read_bytes(),mic.read_bytes()), (b'system', b'microphone'))
        self.assertTrue(all(p.name in self.notices[-1] for p in (mic,self.output)))
        self.assertFalse(self.added)

    def test_microphone_error_stops_system_capture_and_preserves_its_file(self):
        w = self.window
        w._mixed_rec_active = True
        w._mixed_mic_path = self.output.with_name('mic.m4a')
        w._mixed_system_path = self.output
        stopped = Event()
        def save():
            self.output.write_bytes(b'saved system track')
            stopped.set()
        w._system_rec_session = SimpleNamespace(stop=save, is_active=lambda:not stopped.is_set())
        w._on_rec_failed('mic error')
        self.assertTrue(stopped.is_set())
        self.assertIsNone(w._system_rec_session)
        self.assertEqual(self.output.read_bytes(), b'saved system track')
        self.assertFalse(w._mixed_rec_active)

    def test_window_close_during_mix_preserves_finished_recording(self):
        w = self.window
        w.show()
        w._mixed_mic_path = mic = self.output.with_name('mic.m4a')
        w._mixed_system_path = self.output
        w._mixed_output_path = final = self.output.with_name('mixed.m4a')
        for track in (mic,self.output):
            track.write_bytes(b'track')
        w._mixed_rec_active = w._mixed_pending_stop = True
        w._mixed_system_result = SimpleNamespace()
        w._analyze_recording_file = lambda p: {'is_silent':False}
        w._cleanup_mixed_track_paths = MethodType(MainWindow._cleanup_mixed_track_paths,w)
        def mix(_mic, _system, output):
            self.assertTrue(self.release.wait(3))
            output.write_bytes(b'finished mix')
        w._mix_recording_tracks = mix
        def close_during_mix():
            if getattr(w, '_recording_busy','') == '正在合并录音':
                w.close()
                self.release.set()
            else:
                QTimer.singleShot(5, w, close_during_mix)
        QTimer.singleShot(5, w, close_during_mix)
        w._finish_mixed_recording(mic)
        self.assertEqual([a[0] for a in self.added],[str(final)])
        self.assertEqual(final.read_bytes(), b'finished mix')
        self.assertFalse(mic.exists() or self.output.exists())

    def test_queue_acknowledgment_waits_for_save_and_explains_how_to_recover(self):
        from concurrent.futures import Future
        w = self.window
        future = Future()
        batches = SimpleNamespace(enabled=True, closing=False, stage=lambda *a,**kw:future)
        w.extraction_workspace = SimpleNamespace(batches=batches)
        self.output.write_bytes(b'audio')
        w._on_rec_finished(str(self.output))
        self.assertEqual(self.notices, [])
        future.set_exception(OSError('fixture disk full'))
        self.assertIn(str(self.output), self.notices[-1])
        self.assertTrue(self.output.is_file())

    def test_explicit_mixed_cancel_suppresses_late_mic_completion_and_removes_tracks(self):
        w = self.window
        w._mixed_rec_active = w._rec_cancel_requested = True
        w._mixed_system_path = self.output
        w._mixed_mic_path = mic = self.output.with_name('mic.m4a')
        w._mixed_output_path = self.output.with_name('mixed.m4a')
        for track in (mic,self.output):
            track.write_bytes(b'track')
        notifications = []
        w._ensure_recorder = lambda:SimpleNamespace(stop=lambda *,notify:notifications.append(notify))
        w._system_rec_session = self.session
        w._cleanup_mixed_paths = MethodType(MainWindow._cleanup_mixed_paths,w)
        MainWindow._cancel_mixed_recording(w)
        self.assertEqual(notifications,[False])
        self.assertEqual(self.cancelled,[True])
        self.assertFalse(mic.exists() or self.output.exists() or self.added)

    def test_mixed_stop_timeout_can_be_retried_without_discarding_the_session(self):
        from unittest.mock import Mock
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                w = self.window
                w._mixed_rec_active = True
                w._rec_cancel_requested = explicit
                w._mixed_system_result = None
                w._mixed_mic_path = self.output.with_name('mic.m4a')
                w._mixed_system_path = self.output
                w._mixed_output_path = self.output.with_name('mix.m4a')
                w._mixed_mic_path.write_bytes(b'microphone')
                self.output.write_bytes(b'system')
                rec = Mock()
                rec.is_recording.return_value = False
                w._recorder_obj = rec
                w._ensure_recorder = lambda:rec
                w._cleanup_mixed_paths = MethodType(MainWindow._cleanup_mixed_paths,w)
                session = Mock()
                session.stop.side_effect = OSError('cannot finalize yet')
                session.cancel.side_effect = [TimeoutError('helper is stopping'), TimeoutError('still stopping'), None]
                session.is_active.return_value = True
                w._system_rec_session = session
                if explicit:
                    MainWindow._cancel_mixed_recording(w)
                else:
                    w._fail_mixed_recording('mic error')
                self.assertFalse(w._mixed_pending_stop)
                self.assertIs(w._system_rec_session,session)
                self.assertTrue(self.output.exists() and w._mixed_mic_path.exists())
                w._on_rec_finished(str(w._mixed_mic_path))
                w._on_rec_failed('late microphone callback')
                self.assertEqual(session.cancel.call_count, 1)
                self.assertTrue(self.output.exists() and w._mixed_mic_path.exists())
                w._cancel_mixed_recording = MethodType(MainWindow._cancel_mixed_recording,w)
                from PySide6.QtGui import QCloseEvent
                close = QCloseEvent()
                MainWindow.closeEvent(w,close)
                self.assertFalse(close.isAccepted())
                self.assertFalse(getattr(w,'_recording_close_scheduled',False))
                self.assertTrue(w._recording_stop_retry)
                MainWindow._toggle_record(w)
                self.assertIsNone(w._system_rec_session)
                self.assertEqual(self.output.exists(), not explicit)
                if not explicit:
                    self.assertIn('mic error', self.notices[-1])
                    self.assertIn(str(self.output.parent), self.notices[-1])
                self.assertFalse(self.added)
