"""Isolated recording controller tests. Audio devices are never opened."""
from io import StringIO
from pathlib import Path
from queue import Queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from src.core.recording.macos_system_audio import MacOSSystemAudioSession, _reader_thread


class SystemMeterTests(unittest.TestCase):
    def test_levels_follow_audio_and_stale_input_never_blocks_control_messages(self):
        messages = Queue()
        process = Mock()
        process.poll.return_value = None
        session = MacOSSystemAudioSession(None, process, None, messages)
        with patch('src.core.recording.macos_system_audio.time.monotonic', return_value=20) as clock:
            _reader_thread(StringIO('started\nlevel=0\nlevel=0.02\nlevel=nan\nlevel=no\nsample_buffers=12\n'),
                           messages, session._receive_level)
            self.assertEqual([messages.get_nowait(), messages.get_nowait()], ['started', 'sample_buffers=12'])
            self.assertTrue(messages.empty())
            self.assertEqual(session.input_level(), 6)
            clock.return_value += 2
            self.assertEqual(session.input_level(), 0)
            process.poll.return_value = 1
            self.assertEqual(session.input_level(), -1)
            process.poll.return_value = None
            session._receive_level(0)
            self.assertEqual(session.input_level(), 0)
            session._receive_level(1)
            self.assertEqual(session.input_level(), 12)


@unittest.skipUnless(sys.platform == 'darwin', 'macOS native microphone')
class MicMeterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.ui import macos_metered_mic as mic
        self.module = mic
        self.host = QObject()
        self.host._run_recording_call = lambda label, work: work()
        self.rec = mic.MacWorkbenchMicRecorder(self.host)
        self.capture = Mock()
        self.capture.isRecording.return_value = True
        self.capture.currentTime.return_value = 0.
        self.capture.peakPowerForChannel_.side_effect = [float('-inf'), -160.]
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / 'sample.m4a')
        self.finished, self.errors = [], []
        self.rec.finished.connect(self.finished.append)
        self.rec.failed.connect(self.errors.append)
        self.enterContext(patch.object(mic, '_start_capture', return_value=self.capture))
        devices = self.enterContext(patch.object(mic, 'QMediaDevices'))
        devices.defaultAudioInput.return_value.preferredFormat.return_value.channelCount.return_value = 2
        self.clock = self.enterContext(patch.object(mic.time, 'monotonic', return_value=10.))
        self.saved = self.enterContext(patch.object(mic, '_saved_duration', return_value=1.))
        self.rec.start(self.path)
        self.addCleanup(self.rec.stop, notify=False)

    def test_channels_clock_signal_loss_and_recovery(self):
        self.assertEqual(self.rec.input_level(), 0)
        self.capture.currentTime.return_value = .2
        self.clock.return_value += .2
        self.assertEqual(self.rec.input_level(), 0)
        self.assertEqual(self.rec.input_level(), 0)
        self.assertEqual(self.capture.updateMeters.call_count, 1)
        self.assertAlmostEqual(self.rec.capture_started_monotonic, 10.)
        self.clock.return_value += 2
        self.assertEqual(self.rec.input_level(), -1)
        self.capture.currentTime.return_value = 2.2
        self.capture.peakPowerForChannel_.side_effect = [-160., -3.]
        self.assertEqual(self.rec.input_level(), 12)
        self.assertAlmostEqual(self.rec.capture_started_monotonic, 10.)
        self.rec.stop()
        self.rec.stop()
        self.assertEqual(self.finished, [self.path])
        self.assertFalse(self.errors)
        self.assertEqual(self.rec.input_level(), -1)

    def test_interruption_waits_for_busy_operation_then_reports_file_once(self):
        Path(self.path).touch()
        self.host._recording_busy = '正在保存录音'
        self.rec._delegate.failure = '写入中断'
        self.rec._check_capture()
        self.assertTrue(self.rec.is_recording())
        self.host._recording_busy = ''
        self.rec._check_capture()
        self.rec._check_capture()
        self.assertFalse(self.rec.is_recording())
        self.assertEqual(len(self.errors), 1)
        self.assertIn(self.path, self.errors[0])
        self.assertFalse(self.finished)
        self.saved.assert_not_called()

    def test_empty_file_rejected_and_explicit_cancel_settles(self):
        self.saved.return_value = 0.
        self.rec.stop()
        self.assertTrue(self.errors)
        self.assertFalse(self.finished)
        self.rec.start(self.path)
        self.host._rec_cancel_requested = True
        self.rec.stop()
        self.assertEqual(self.finished, [self.path])
        self.assertEqual(len(self.errors), 1)
