"""F9 / debug-vision export for the augment title strip."""

from __future__ import annotations

import time
from pathlib import Path

from PIL import Image, ImageDraw

from ..core.paths import PROJECT_ROOT
from ..data.models import AugmentMatch, OCRLine
from .title_strip import CardCluster


def save_vision_debug(
    strip: Image.Image,
    processed: Image.Image,
    clusters: list[CardCluster],
    lines: list[OCRLine],
    matches: list[AugmentMatch],
    *,
    output_dir: Path | None = None,
    fullscreen: Image.Image | None = None,
) -> Path:
    target = output_dir or (PROJECT_ROOT / "debug_output")
    target.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    run_dir = target / stamp
    run_dir.mkdir(parents=True, exist_ok=True)

    strip.save(run_dir / "title_strip_raw.png")
    processed.save(run_dir / "title_strip_processed.png")

    annotated = strip.convert("RGB").copy()
    draw = ImageDraw.Draw(annotated)
    draw.rectangle((0, 0, annotated.width - 1, annotated.height - 1), outline="#2F80ED", width=3)
    for index, cluster in enumerate(clusters, 1):
        box = (
            max(0, int(cluster.x_min)),
            max(0, int(cluster.y_min)),
            min(annotated.width - 1, int(cluster.x_max)),
            min(annotated.height - 1, int(cluster.y_max)),
        )
        draw.rectangle(box, outline="#3DDC97", width=2)
        draw.text((box[0] + 3, max(0, box[1] - 12)), str(index), fill="#3DDC97")
    annotated.save(run_dir / "annotated_strip.png")
    if fullscreen is not None:
        fullscreen.convert("RGB").save(run_dir / "game_fullscreen.png")

    lines_out = [
        f"cards={len(matches)} clusters={len(clusters)} ocr_lines={len(lines)}",
        "matches=" + ", ".join(f"{m.augment.name}:{m.raw_text}:{m.match_score:.3f}" for m in matches),
        "",
        "x_center_ratio | confidence | text | name | score",
    ]
    for cluster in clusters:
        match = next((m for m in matches if abs(m.x_center_ratio - cluster.x_center_ratio) < 0.02), None)
        lines_out.append(
            f"{cluster.x_center_ratio:.3f} | {cluster.confidence:.3f} | {cluster.text} | "
            f"{match.augment.name if match else 'UNMATCHED'} | "
            f"{match.match_score if match else 0:.3f}"
        )
    lines_out.extend(["", "raw_ocr:"])
    lines_out.extend(f"{line.confidence:.3f}\t{line.text}" for line in lines)
    (run_dir / "ocr_log.txt").write_text("\n".join(lines_out) + "\n", encoding="utf-8")
    return run_dir
