"""Workbench microphone recording and metering from one macOS audio recorder."""
import math
from pathlib import Path
import time

import objc
from Foundation import NSBundle, NSObject, NSURL
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtMultimedia import QMediaDevices

from ..core.recording.levels import level_step


class LuluMicRecordingDelegate(NSObject):
    @objc.typedSelector(b'v@:@' + objc._C_NSBOOL)
    def audioRecorderDidFinishRecording_successfully_(self, recorder, success):
        if not success:
            self.failure = '麦克风录音保存失败'

    @objc.typedSelector(b'v@:@@')
    def audioRecorderEncodeErrorDidOccur_error_(self, recorder, error):
        self.failure = '麦克风录音写入失败，请检查保存位置和剩余空间'


def _start_capture(path, delegate, channels):
    if not NSBundle.bundleWithPath_('/System/Library/Frameworks/AVFAudio.framework').load():
        raise RuntimeError('无法打开系统录音组件')
    url = NSURL.fileURLWithPath_(path)
    settings = {'AVFormatIDKey': int.from_bytes(b'aac ', 'big'), 'AVSampleRateKey': 48000,
                'AVNumberOfChannelsKey': channels, 'AVEncoderBitRateKey': 128000}
    capture = objc.lookUpClass('AVAudioRecorder').alloc().initWithURL_settings_error_(url, settings, objc.NULL)
    if capture is None:
        raise RuntimeError('无法创建录音文件，请检查保存位置')
    capture.setDelegate_(delegate)
    capture.setMeteringEnabled_(True)
    if not capture.record():
        capture.setDelegate_(None)
        raise RuntimeError('无法开始录音，请检查麦克风权限、输入设备和保存位置')
    return capture


def _saved_duration(path):
    audio = objc.lookUpClass('AVAudioFile').alloc().initForReading_error_(NSURL.fileURLWithPath_(path), objc.NULL)
    if audio is None or audio.length() <= 0:
        return 0.
    return audio.length() / audio.processingFormat().sampleRate()


class MacWorkbenchMicRecorder(QObject):
    tick = Signal(int)
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self._run = parent._run_recording_call
        self._capture = None
        self.capture_started_monotonic = None
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._check_capture)

    def has_input(self):
        return not QMediaDevices.defaultAudioInput().isNull()

    def is_recording(self):
        return self._capture is not None

    def start(self, path):
        if self.is_recording():
            return
        self._path = str(path)
        self.capture_started_monotonic = None
        self._last_second = -1
        self._duration = 0.
        self._meter_time = -1.
        self._step = 0
        self._delegate = LuluMicRecordingDelegate.alloc().init()
        self._delegate.failure = ''
        try:
            self._channels = max(1, min(2, QMediaDevices.defaultAudioInput().preferredFormat().channelCount()))
            self._capture = self._run('正在准备录音', lambda: _start_capture(self._path, self._delegate, self._channels))
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self._advanced = time.monotonic()
        self._observe_time()
        self._timer.start()

    def _observe_time(self):
        duration = self._capture.currentTime()
        if math.isfinite(duration) and duration > self._duration:
            self._duration = duration
            self._advanced = time.monotonic()
            origin = self._advanced - duration
            if self.capture_started_monotonic is None or origin < self.capture_started_monotonic:
                self.capture_started_monotonic = origin

    def input_level(self):
        capture = self._capture
        if capture is None or not capture.isRecording():
            return -1
        self._observe_time()
        if time.monotonic() - self._advanced > 1.5:
            return -1
        if self._duration == 0:
            return 0
        if self._duration != self._meter_time:
            self._meter_time = self._duration
            capture.updateMeters()
            self._step = level_step(max(capture.peakPowerForChannel_(n) for n in range(self._channels)))
        return self._step

    def _check_capture(self):
        capture = self._capture
        if capture is None:
            return
        if self._delegate.failure or not capture.isRecording():
            if getattr(self.parent(), '_recording_busy', ''):
                return
            self.stop(error=self._delegate.failure or '麦克风输入已中断')
            return
        self._observe_time()
        second = int(self._duration)
        if second != self._last_second:
            self._last_second = second
            self.tick.emit(second)

    def stop(self, *, notify=True, error=''):
        capture = self._capture
        if capture is None:
            return
        self._timer.stop()
        self._observe_time()
        self._capture = None
        discard = getattr(self.parent(), '_rec_cancel_requested', False)

        def finalize():
            stop_time = time.monotonic()
            capture.stop()
            if notify and not discard and not error and not self._delegate.failure:
                return stop_time, _saved_duration(self._path)
            return stop_time, 0.
        try:
            stop_time, duration = self._run('正在保存录音', finalize)
            error = error or self._delegate.failure
            if getattr(self.parent(), '_rec_cancel_requested', False):
                error = ''
            elif not error and not duration:
                error = '没有采集到可读的麦克风录音'
            elif duration and self.capture_started_monotonic is None:
                self.capture_started_monotonic = stop_time - duration
        except Exception:
            error = '麦克风录音保存失败'
        finally:
            capture.setDelegate_(None)
        if notify:
            if error:
                path = Path(self._path)
                if path.is_file():
                    error += f'。可检查本次文件：{path}'
                self.failed.emit(error)
            else:
                self.finished.emit(self._path)
