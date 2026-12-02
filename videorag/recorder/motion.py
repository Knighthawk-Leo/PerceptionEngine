"""CPU motion analysis on a small grayscale copy of each sampled frame.

Score = mean over grid cells of foreground fraction above that cell's noise floor. The floor is a tracked
75th percentile per cell: it rises for things that flicker most of the time (LED strings, rack lights,
on-screen clocks) but stays near zero in cells that are only occasionally busy, so a corridor people walk
through often does not become less sensitive.

The detector also watches the camera's own view and reports events the recorder treats as possible tampering:
  view_lost        contrast or sharpness collapses against the scene's baseline (lens covered, blinded, sprayed)
  large_occlusion  something fills a large part of the frame (an object held close to the lens)
  global_change    most of the picture changes at once (camera turned, lights switched, lens covered)
After a global change the background is relearned with a short warm-up, so the camera does not go blind at the
moment someone interferes with it.
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from videorag.config import RecorderParams

CELL_ACTIVE = 0.02
FLOOR_QUANTILE = 0.75
FLOOR_STEP = 0.002
OCCLUSION_RATIO = 0.30          # fraction of the frame that is foreground at once
RELEARN_WARMUP_S = 2.0          # warm-up after a global change (the first start uses warmup_s)
VIEW_BASELINE_S = 120.0         # time constant of the contrast / sharpness baseline
VIEW_LOST_CONTRAST = 0.40       # contrast below this share of baseline
VIEW_LOST_SHARPNESS = 0.20      # or sharpness below this share of baseline


@dataclass(slots=True)
class MotionSample:
    score: float
    grid: np.ndarray
    raw_fraction: float
    global_change: bool
    warming_up: bool
    event: str | None = None
    detail: dict | None = None


class MotionDetector:
    def __init__(self, p: RecorderParams, src_width: int, src_height: int):
        self.p = p
        self.w = p.analysis_width
        self.h = max(2, round(src_height * self.w / src_width / 2) * 2)
        self.rows, self.cols = p.grid_rows, p.grid_cols
        self.kernel = np.ones((3, 3), np.uint8)
        self.static_keep = self._static_keep_mask()
        self.cell_keep = cv2.resize(self.static_keep.astype(np.float32), (self.cols, self.rows),
                                    interpolation=cv2.INTER_AREA)
        self.duty_alpha = 1.0 / (p.analysis_fps * 600)
        self.view_alpha = 1.0 / (p.analysis_fps * VIEW_BASELINE_S)
        self.base_contrast: float | None = None
        self.base_sharp: float | None = None
        self.view_n = 0
        self._reset(p.warmup_s)

    def _reset(self, warmup_s: float) -> None:
        self.mog = cv2.createBackgroundSubtractorMOG2(
            history=int(self.p.analysis_fps * 60), varThreshold=16, detectShadows=False)
        self.n = 0
        self.floor = np.zeros((self.rows, self.cols), np.float32)
        self.duty = np.zeros((self.rows, self.cols), np.float32)
        self.warmup = int(self.p.analysis_fps * warmup_s)

    def _static_keep_mask(self) -> np.ndarray:
        keep = np.ones((self.h, self.w), bool)
        for x1, y1, x2, y2 in self.p.ignore_regions:
            keep[int(y1 * self.h):int(np.ceil(y2 * self.h)), int(x1 * self.w):int(np.ceil(x2 * self.w))] = False
        return keep

    def _view(self, gray: np.ndarray) -> tuple[str | None, dict]:
        """Contrast and sharpness against a slow baseline; a collapse means the view itself was lost."""
        contrast = float(gray.std())
        sharp = float(cv2.Laplacian(gray, cv2.CV_32F).var())
        self.view_n += 1
        detail = {"contrast": round(contrast, 1), "sharpness": round(sharp, 1)}
        ready = self.view_n > self.p.analysis_fps * 10 and self.base_contrast and self.base_sharp
        lost = bool(ready and (contrast < VIEW_LOST_CONTRAST * self.base_contrast
                               or sharp < VIEW_LOST_SHARPNESS * self.base_sharp))
        if not lost:
            a = max(1.0 / self.view_n, self.view_alpha)
            self.base_contrast = contrast if self.base_contrast is None else self.base_contrast + a * (contrast - self.base_contrast)
            self.base_sharp = sharp if self.base_sharp is None else self.base_sharp + a * (sharp - self.base_sharp)
        if ready:
            detail.update(contrast_ratio=round(contrast / self.base_contrast, 2), sharpness_ratio=round(sharp / self.base_sharp, 2))
        return ("view_lost" if lost else None), detail

    def update(self, gray: np.ndarray) -> MotionSample:
        view_event, view_detail = self._view(gray)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        fg = self.mog.apply(blur)
        fg = (fg > 127).astype(np.uint8)
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, self.kernel)
        fg[~self.static_keep] = 0
        raw_fraction = float(fg.mean())
        self.n += 1
        warming = self.n <= self.warmup

        if not warming and raw_fraction > self.p.global_change_ratio:
            # Camera turned or covered, or the lights switched: relearn quickly and report it.
            self._reset(RELEARN_WARMUP_S)
            detail = {"changed": round(raw_fraction, 2), **view_detail}
            return MotionSample(0.0, np.zeros((self.rows, self.cols), np.float32), raw_fraction, True, True,
                                view_event or "global_change", detail)

        cells = cv2.resize(fg.astype(np.float32), (self.cols, self.rows), interpolation=cv2.INTER_AREA)
        cells = np.where(self.cell_keep > 0, cells / np.maximum(self.cell_keep, 1e-6), 0.0)

        above = cells > self.floor
        self.floor += np.where(above, FLOOR_STEP * FLOOR_QUANTILE, -FLOOR_STEP * (1 - FLOOR_QUANTILE))
        np.maximum(self.floor, 0.0, out=self.floor)
        effective = np.maximum(cells - self.floor - CELL_ACTIVE, 0.0)

        keep_cells = self.cell_keep > 0.5
        if self.p.auto_mask:
            self.duty += max(1.0 / self.n, self.duty_alpha) * ((cells > CELL_ACTIVE).astype(np.float32) - self.duty)
            keep_cells &= self.duty < self.p.auto_mask_duty
        effective = np.where(keep_cells, effective, 0.0).astype(np.float32)

        score = 0.0 if warming else float(effective.sum() / max(int(keep_cells.sum()), 1))
        event, detail = view_event, view_detail
        if event is None and not warming and raw_fraction >= OCCLUSION_RATIO:
            event, detail = "large_occlusion", {"covered": round(raw_fraction, 2), **view_detail}
        return MotionSample(score, effective, raw_fraction, False, warming, event, detail if event else None)
