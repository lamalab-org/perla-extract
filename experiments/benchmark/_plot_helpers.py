"""Shared constants, styling, and CSV helpers for benchmark publication figures."""

from __future__ import annotations

import csv
import math
import sys
from pathlib import Path
from typing import Any

_BENCH_DIR = str(Path(__file__).resolve().parent)
if _BENCH_DIR not in sys.path:
    sys.path.insert(0, _BENCH_DIR)

from _common import AMBER, INK, MUTED  # noqa: E402, F401
from _common import LINE as HAIRLINE  # noqa: E402, F401
from _common import RED as ALERT  # noqa: E402, F401
from _common import SUB as SUBINK  # noqa: E402, F401

GROUP_ORDER: tuple[str, ...] = (
    "performance",
    "material_device_identity",
    "processing",
    "stability",
)
GROUP_LABELS: dict[str, str] = {
    "performance": "Performance",
    "material_device_identity": "Material & device",
    "processing": "Processing",
    "stability": "Stability",
}

OBSERVABLE_ORDER: tuple[str, ...] = ("PCE", "Voc", "Jsc", "FF", "Bandgap", "T80")
OBSERVABLE_DISPLAY: dict[str, str] = {
    "PCE": "PCE (%)",
    "Voc": r"$V_{\mathrm{oc}}$ (V)",
    "Jsc": r"$J_{\mathrm{sc}}$ (mA cm$^{-2}$)",
    "FF": "FF (%)",
    "Bandgap": r"$E_{\mathrm{g}}$ (eV)",
    "T80": r"$T_{80}$ (h)",
}

STAGE_ORDER: tuple[str, ...] = (
    "parse",
    "distill",
    "read",
    "assemble",
    "refine",
    "repair",
    "enrich",
    "validate",
)

# Restrained Tufte / Doumont ink palette (calm editorial hierarchy)
NI_FILL = "#2e7d32"
STAGE_PALETTE: tuple[str, ...] = (
    "#355c7d",  # parse (slate blue)
    "#6c8ebf",  # distill
    "#2e7d9b",  # read (muted teal)
    "#d49a4a",  # assemble (warm ochre)
    "#c9705b",  # refine (muted terracotta)
    "#7c6d9c",  # repair (muted plum)
    "#8c959f",  # enrich (neutral grey)
    "#b0b8c1",  # validate
)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _flt(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        val = float(value)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _style_palette(plt: Any) -> list[str]:
    colors = plt.rcParams["axes.prop_cycle"].by_key().get("color", [])
    return list(colors) or [
        "#1f5a8a",
        "#c97b2b",
        "#2e7d32",
        "#b94a48",
        "#6b5b95",
        "#7f7f7f",
    ]


def _clean_spines(ax: Any, *, keep_left: bool = True, keep_bottom: bool = True) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_visible(keep_left)
    ax.spines["bottom"].set_visible(keep_bottom)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(SUBINK)
        ax.spines[side].set_linewidth(0.7)
    ax.tick_params(colors=SUBINK, width=0.7, length=3.0)


def _panel_label(ax: Any, letter: str, *, x: float = -0.10, y: float = 1.07) -> None:
    ax.text(
        x,
        y,
        letter,
        transform=ax.transAxes,
        fontsize=10.5,
        fontweight="bold",
        color=INK,
        va="bottom",
        ha="left",
    )


def _save_all(fig: Any, out_dir: Path, stem: str) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for ext in ("pdf", "png", "svg"):
        path = out_dir / f"{stem}.{ext}"
        fig.savefig(path, bbox_inches="tight", dpi=300)
        written.append(path)
    return written


def _r2_score(y_true: list[float], y_pred: list[float]) -> float | None:
    if len(y_true) < 2:
        return None
    mean_y = sum(y_true) / len(y_true)
    ss_tot = sum((y - mean_y) ** 2 for y in y_true)
    if ss_tot <= 1e-12:
        return None
    ss_res = sum((yt - yp) ** 2 for yt, yp in zip(y_true, y_pred))
    return 1.0 - ss_res / ss_tot


def _spread_label_ys(
    targets: list[float], min_gap: float, lo: float, hi: float
) -> list[float]:
    """Greedy non-overlapping vertical label placement (Doumont direct labeling)."""

    if not targets:
        return []
    indexed = sorted(enumerate(targets), key=lambda item: item[1])
    placed = [0.0] * len(targets)
    ys = [max(lo, min(hi, y)) for _, y in indexed]
    for i in range(1, len(ys)):
        if ys[i] - ys[i - 1] < min_gap:
            ys[i] = ys[i - 1] + min_gap
    overflow = ys[-1] - hi
    if overflow > 0:
        ys = [y - overflow for y in ys]
        for i in range(len(ys) - 2, -1, -1):
            if ys[i + 1] - ys[i] < min_gap:
                ys[i] = ys[i + 1] - min_gap
    for (orig_idx, _), y in zip(indexed, ys):
        placed[orig_idx] = y
    return placed


def _format_usd_tick(val: float, _pos: Any = None) -> str:
    if val >= 1.0:
        return f"${val:.0f}" if abs(val - round(val)) < 1e-6 else f"${val:.2f}"
    return f"${val:.2f}"


def _is_human_scratch_label(arm_id: str, arm_label: str) -> bool:
    text = f"{arm_id} {arm_label}".casefold()
    if any(tok in text for tok in ("+ llm", "+llm", "human+llm", "adjudicat", "corrected")):
        return False
    return any(tok in text for tok in ("from scratch", "human_scratch", "scratch", "manual"))


def _is_adjudicated_label(text: str) -> bool:
    low = text.casefold()
    return any(tok in low for tok in ("+ llm", "+llm", "human+llm", "adjudicat", "corrected"))


