"""Map decibels relative to full scale to a twelve-step visual meter."""
import math


def level_step(dbfs: float) -> int:
    if dbfs <= -60:
        return 0
    if not math.isfinite(dbfs):
        return -1
    return min(12, math.ceil((dbfs + 60) / 5))
