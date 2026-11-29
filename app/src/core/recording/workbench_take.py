"""Assemble native capture segments at their positions on one pause-aware clock."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import audioop
import math
import subprocess

from .audio_tools import _ffmpeg_exe, RecordingAudioError
from .levels import level_step

RATE = 48000
FRAME_BYTES = 4  # stereo, signed 16-bit


@dataclass(frozen=True)
class Part:
    bit: int
    path: Path
    position: int
    trim: int
    frames: int


def aligned_part(bit, path, gate, origin, end, position):
    begin = max(gate, origin)
    return Part(bit, path, round((position + begin - gate) * RATE),
                round((begin - origin) * RATE), max(0, round((end - begin) * RATE)))


def save_take(parts: list[Part], duration: float, work: Path, output: Path) -> list[list[int]]:
    """Use sparse stems and bounded decoder pipes, even for a long silent take."""
    frames = max(1, round(duration * RATE))
    exe = _ffmpeg_exe()
    inputs = []
    stems = []
    candidate = work / '成品.m4a'
    peaks = [[0] * 96 for _ in range(2)]
    try:
        for bit in (1, 2):
            spans = [part for part in parts if part.bit == bit and part.frames and part.position < frames]
            if not spans:
                continue
            raw = work / f'mix-{bit}.pcm'
            stems.append(raw)
            with raw.open('wb') as dest:
                dest.truncate(frames * FRAME_BYTES)
                for part in spans:
                    count = min(frames - part.position, part.frames)
                    dest.seek(part.position * FRAME_BYTES)
                    cmd = [exe, '-nostdin', '-v', 'error', '-ss', f'{part.trim / RATE:.9f}',
                           '-i', str(part.path), '-t', f'{count / RATE:.9f}', '-ar', str(RATE),
                           '-ac', '2', '-f', 's16le', 'pipe:1']
                    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as decoder:
                        try:
                            remaining = count * FRAME_BYTES
                            while block := decoder.stdout.read(262144):
                                if remaining:
                                    data = block[:remaining]
                                    first = dest.tell() // FRAME_BYTES
                                    last = first + len(data) // FRAME_BYTES
                                    for bin_id in range(first * 96 // frames, (last - 1) * 96 // frames + 1):
                                        a = max(first, (bin_id * frames + 95) // 96) - first
                                        b = min(last, ((bin_id + 1) * frames + 95) // 96) - first
                                        peak = audioop.max(data[a*FRAME_BYTES:b*FRAME_BYTES], 2)
                                        value = level_step(20 * math.log10(max(1, peak) / 32768))
                                        peaks[bit-1][bin_id] = max(peaks[bit-1][bin_id], value)
                                    dest.write(data)
                                    remaining -= len(data)
                            if decoder.wait():
                                raise RecordingAudioError(f'不能读取录音片段 {part.path.name}')
                        except BaseException:
                            decoder.kill()
                            raise
            inputs.extend(['-f', 's16le', '-ar', str(RATE), '-ac', '2', '-i', str(raw)])
        mix = []
        if len(stems) == 2:
            mix = ['-filter_complex', 'amix=inputs=2:normalize=0,alimiter=level=0:latency=1']
        if not inputs:
            inputs = ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo']
        cmd = [exe, '-nostdin', '-v', 'error', '-y', *inputs, *mix, '-t', f'{frames / RATE:.9f}',
               '-c:a', 'aac', '-b:a', '160k', str(candidate)]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
        if candidate.stat().st_size < 64:
            raise RecordingAudioError('录音文件未写完整')
        os.replace(candidate, output)
        return peaks
    finally:
        for raw in stems:
            raw.unlink(missing_ok=True)
