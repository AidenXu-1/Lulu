"""The workbench owns one take. Each input can enter and leave it independently."""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import shutil
import tempfile
import time

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput

from ..core.recording import RecordingRequest, RecordingSource, RecordingUse
from ..core.recording.levels import level_step
from ..core.recording.workbench_take import aligned_part, save_take


@dataclass
class OpenInput:
    device: object
    path: Path
    gate: float
    position: float
    channels: int = 0
    delegate: object = None
    end: float | None = None
    origin: float | None = None


class DualRecording(QObject):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.phase = 'idle'
        self.mask = 1
        self.busy = False
        self.opened = {}
        self.parts = []
        self.failed_parts = set()
        self.work = None
        self.output = self.last_output = None
        self.accumulated = self.started = self.last_duration = 0.
        self.peaks = []
        self.player = None
        self.serial = 0
        self.watch = QTimer(self)
        self.watch.setInterval(750)
        self.watch.timeout.connect(self.check_devices)

    @property
    def active(self):
        return self.work is not None or self.busy

    def elapsed(self, now=None):
        if self.started:
            return self.accumulated + (time.monotonic() if now is None else now) - self.started
        return self.accumulated

    def view(self):
        playing = bool(self.player and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
        return dict(phase=self.phase, mask=self.mask, busy=self.busy, saved=bool(self.last_output),
                    playing=playing, seconds=self.accumulated if self.work else self.last_duration,
                    peaks=self.peaks if self.phase in ('idle', 'done') else [])

    def meters(self):
        values = [0, 0]
        if self.phase == 'live':
            for bit, part in tuple(self.opened.items()):
                if part.end is not None:
                    continue
                try:
                    if bit == 2:
                        values[1] = part.device.input_level()
                    else:
                        part.device.updateMeters()
                        values[0] = level_step(max(part.device.peakPowerForChannel_(n) for n in range(part.channels)))
                except Exception:
                    values[bit-1] = -1
        sec = self.elapsed() if self.active else self.last_duration
        if not self.active and self.player and self.player.playbackState() != QMediaPlayer.PlaybackState.StoppedState:
            sec = self.player.position() / 1000
        return [*values, sec]

    def apply(self, operation, bit=None):
        if self.busy:
            return
        if operation == 'play':
            if not self.active:
                self.play()
            return
        if operation == 'input' and (type(bit) is not int or bit not in (1, 2)):
            raise ValueError('未知录音声源')
        self.busy = True
        try:
            if operation == 'input' and self.phase not in ('retry', 'saving'):
                self.change_input(bit)
            elif operation == 'start' and not self.work:
                self.begin()
            elif operation == 'pause' and self.phase == 'live':
                self.freeze()
            elif operation == 'resume' and self.phase == 'paused':
                self.resume()
            elif operation == 'finish' and self.work:
                self.finish()
            elif operation == 'discard' and self.work:
                self.discard()
        finally:
            self.busy = False
            self.main._publish_extraction_state()

    def begin(self):
        path = self.main._recording_path('录音')
        if not path:
            return
        if self.player:
            self.player.stop()
        self.output = Path(path)
        self.work = Path(tempfile.mkdtemp(prefix='.lulu-录音-', dir=self.output.parent))
        self.parts = []
        self.accumulated = 0.
        self.phase = 'preparing'
        self.main._rec_title = f'录音 {self.main._rec_started_label}'
        wanted = self.mask
        self.resume()
        if wanted and not self.mask:
            self.discard()
            self.mask = wanted

    def resume(self):
        for bit in (2, 1):
            if self.mask & bit:
                self.open_input(bit)
        now = time.monotonic()
        for part in self.opened.values():
            part.gate, part.position = now, self.accumulated
        self.started = now
        self.phase = 'live'
        self.watch.start()

    def open_input(self, bit):
        from . import macos_metered_mic as mic
        self.serial += 1
        path = self.work / f"{self.serial:05d}-{'麦克风' if bit == 1 else '系统音'}.m4a"
        gate = time.monotonic()
        part = OpenInput(None, path, gate, self.elapsed(gate))
        try:
            if bit == 1:
                input_device = mic.QMediaDevices.defaultAudioInput()
                if input_device.isNull():
                    raise ValueError('没有检测到麦克风设备')
                part.channels = max(1, min(2, input_device.preferredFormat().channelCount()))
                part.delegate = mic.LuluMicRecordingDelegate.alloc().init()
                part.delegate.failure = ''
                part.device = self.main._run_recording_call('正在准备录音',
                    lambda: mic._start_capture(str(path), part.delegate, part.channels))
            else:
                request = RecordingRequest(RecordingSource.SYSTEM_AUDIO, path, RecordingUse.TRANSCRIPTION,
                                           metadata={'workbench_part': True})
                backend = self.main._ensure_system_audio_backend()
                part.device = self.main._run_recording_call('正在准备录音', lambda: backend.start(request))
            self.opened[bit] = part
        except Exception as exc:
            self.mask &= ~bit
            self.main._toast(str(exc) if bit == 1 else self.main._friendly_system_recording_error(exc))

    def change_input(self, bit):
        if self.phase == 'live' and self.mask & bit:
            now = time.monotonic()
            try:
                self.seal(bit, now)
            except Exception as exc:
                self.freeze(now)
                self.phase = 'retry'
                self.main._toast(f'声音片段未能保存，可重试结束录音。{exc}')
                return
        self.mask ^= bit
        if self.phase == 'live' and self.mask & bit:
            self.open_input(bit)

    def seal(self, bit, end):
        part = self.opened.get(bit)
        if part is None:
            return
        if part.end is None:
            part.end = end
        if bit == 2:
            origin = self.main._run_recording_call('正在停止声源', part.device.finish_workbench_part)
        else:
            def stop_mic():
                if part.origin is None:
                    now = time.monotonic()
                    duration = part.device.currentTime()
                    part.device.stop()
                    part.device.setDelegate_(None)
                    if part.delegate.failure:
                        return None
                    if not math.isfinite(duration) or duration <= 0:
                        from .macos_metered_mic import _saved_duration
                        duration = _saved_duration(str(part.path))
                    part.origin = now - max(0., duration)
                return part.origin
            origin = self.main._run_recording_call('正在停止声源', stop_mic)
            if part.delegate.failure:
                self.failed_parts.add(part.path)
                origin = None
        if origin is not None:
            self.parts.append(aligned_part(bit, part.path, part.gate, origin, part.end, part.position))
        self.opened.pop(bit)

    def freeze(self, cut=None):
        now = time.monotonic() if cut is None else cut
        self.accumulated = self.elapsed(now)
        self.started = 0.
        self.phase = 'paused'
        self.watch.stop()
        errors = []
        for bit in tuple(self.opened):
            try:
                self.seal(bit, now)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            self.phase = 'retry'
            self.main._toast('；'.join(errors) + f'。素材保留在 {self.work}')

    def finish(self):
        self.freeze()
        if self.opened:
            return
        if self.failed_parts and not any(part.frames > 0 for part in self.parts):
            self.phase = 'paused'
            self.main._toast(f'麦克风写入失败，本次没有可合成的声音。可继续录音，原始片段保留在 {self.work}')
            return
        self.phase = 'saving'
        try:
            peaks = self.main._run_recording_call('正在保存录音', lambda: save_take(
                self.parts, self.accumulated, self.work, self.output))
        except Exception as exc:
            self.phase = 'retry'
            self.main._toast(f'录音尚未合成，可重试结束录音。素材保留在 {self.work}。{exc}')
            return
        self.peaks = peaks
        self.last_duration, self.last_output = self.accumulated, self.output
        recovery = self.work if self.failed_parts else None
        self.cleanup(keep_failed=bool(recovery))
        self.phase = 'done'
        self.main._queue_saved_recording(self.last_output, '录音')
        if recovery:
            self.main._toast(f'已保存有效录音。麦克风写入失败的原始片段保留在 {recovery}')

    def cleanup(self, *, keep_failed=False):
        self.watch.stop()
        try:
            if keep_failed:
                for part in self.parts:
                    if part.path not in self.failed_parts:
                        part.path.unlink(missing_ok=True)
            else:
                shutil.rmtree(self.work)
        except OSError:
            self.main._toast(f'临时声音片段仍保存在 {self.work}')
        self.work = self.output = None
        self.started = self.accumulated = 0.
        self.parts = []
        self.failed_parts.clear()

    def discard(self):
        self.watch.stop()
        for bit, part in tuple(self.opened.items()):
            if bit == 2:
                self.main._run_recording_call('正在停止声源', part.device.cancel)
            else:
                part.device.stop()
                part.device.setDelegate_(None)
            self.opened.pop(bit)
        self.cleanup()
        self.phase = 'done' if self.last_output else 'idle'

    def check_devices(self):
        if self.busy or self.phase != 'live':
            return
        for bit, part in tuple(self.opened.items()):
            alive = part.device.is_active() if bit == 2 else part.device.isRecording() and not part.delegate.failure
            if not alive:
                self.apply('input', bit)
                self.main._toast(('麦克风' if bit == 1 else '系统声音') + '采集中断，请检查设备。')
                return

    def play(self):
        if self.last_output is None or not self.last_output.is_file():
            raise ValueError('录音文件已移动或不存在')
        if self.player is None:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
            self.player.playbackStateChanged.connect(lambda *_: self.main._publish_extraction_state())
            self.player.errorOccurred.connect(lambda *_: self.main._toast('回听失败，请检查录音文件和播放设备。'))
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            url = QUrl.fromLocalFile(str(self.last_output))
            if self.player.source() != url:
                self.player.setSource(url)
            self.player.play()
