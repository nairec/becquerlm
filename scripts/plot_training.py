#!/usr/bin/env python3
"""
Genera y actualiza en tiempo real `training-results.svg` a partir de los CSV
en `training-history/` (train_loss y val_loss).

Uso:
    py -3 -I scripts/plot_training.py --watch
    py -3 -I scripts/plot_training.py --watch --interval 2 --history-dir training-history --output training-results.svg
"""

from __future__ import annotations

import argparse
import csv
import html
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

PALETTE = [
    ("#2563eb", ""),
    ("#be185d", "6 4"),
    ("#047857", ""),
    ("#9333ea", ""),
    ("#b45309", "5 6"),
    ("#087e9d", ""),
    ("#d12d2d", ""),
    ("#151b29", ""),
    ("#aa317d", ""),
    ("#10934b", ""),
    ("#c2410c", "8 4"),
    ("#0f766e", "3 4"),
]


@dataclass
class RunSeries:
    name: str
    steps: list[int]
    train_losses: list[float]
    val_losses: list[float]


def load_csv(path: Path) -> RunSeries | None:
    steps: list[int] = []
    train_losses: list[float] = []
    val_losses: list[float] = []

    try:
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                return None
            for row in reader:
                try:
                    step = int(row["step"])
                    tr = float(row["train_loss"])
                    va = float(row["val_loss"])
                except (KeyError, TypeError, ValueError):
                    continue
                if math.isfinite(tr) and math.isfinite(va):
                    steps.append(step)
                    train_losses.append(tr)
                    val_losses.append(va)
    except OSError:
        return None

    if not steps:
        return None
    return RunSeries(name=path.stem, steps=steps, train_losses=train_losses, val_losses=val_losses)


def load_all_runs(history_dir: Path) -> list[RunSeries]:
    if not history_dir.exists():
        return []
    runs: list[RunSeries] = []
    for csv_path in sorted(history_dir.glob("*.csv")):
        run = load_csv(csv_path)
        if run is not None:
            runs.append(run)
    return runs


def nice_step(max_val: float, target_ticks: int = 5) -> float:
    if max_val <= 0:
        return 1.0
    raw = max_val / target_ticks
    exp = 10 ** math.floor(math.log10(raw))
    frac = raw / exp
    if frac <= 1.0:
        nice = 1.0
    elif frac <= 2.0:
        nice = 2.0
    elif frac <= 5.0:
        nice = 5.0
    else:
        nice = 10.0
    return nice * exp


def fmt(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def build_svg(runs: list[RunSeries], title: str) -> str:
    width = 1200
    legend_cols = 4
    legend_rows = max(1, math.ceil(len(runs) / legend_cols))
    legend_top = 84
    legend_row_h = 20

    plot_top = legend_top + legend_rows * legend_row_h + 36
    plot_h = 340
    plot_bottom = plot_top + plot_h
    height = plot_bottom + 76

    left_x0, left_x1 = 85.0, 550.0
    right_x0, right_x1 = 665.0, 1130.0
    panel_w = left_x1 - left_x0

    max_step = max((max(r.steps) for r in runs), default=1000)
    x_tick = nice_step(max_step, target_ticks=4)
    x_max = max(x_tick, math.ceil(max_step / x_tick) * x_tick)
    use_thousands = x_max >= 2000

    all_losses = [v for r in runs for v in (*r.train_losses, *r.val_losses)]
    max_loss = max(all_losses, default=6.0)
    y_tick = nice_step(max_loss, target_ticks=6)
    y_max = max(y_tick, math.ceil((max_loss * 1.05) / y_tick) * y_tick)

    def map_x(step: int, x0: float) -> float:
        return x0 + (step / x_max) * panel_w

    def map_y(loss: float) -> float:
        return plot_bottom - (loss / y_max) * plot_h

    lines: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="group" aria-labelledby="chart-title chart-desc">',
        f'<title id="chart-title">{html.escape(title)}</title>',
        '<desc id="chart-desc">Training and validation loss from training-history CSV logs. '
        'Hover or tap near a curve to inspect samples.</desc>',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        "<style>"
        "text{font-family:Segoe UI,Arial,sans-serif;fill:#172033}"
        ".title{font-size:24px;font-weight:700}"
        ".subtitle{font-size:13px;fill:#536176}"
        ".panel{font-size:17px;font-weight:650}"
        ".axis{font-size:12px;fill:#536176}"
        ".legend{font-size:13px}"
        ".grid{stroke:#e6eaf0;stroke-width:1}"
        ".line{fill:none;stroke-width:2.5;stroke-linecap:round;stroke-linejoin:round}"
        "</style>",
        f'<text x="{width // 2}" y="36" text-anchor="middle" class="title">{html.escape(title)}</text>',
        f'<text x="{width // 2}" y="59" text-anchor="middle" class="subtitle">'
        f'Loss measured in nats per target token | Runs: {len(runs)}</text>',
    ]

    # Leyenda
    col_w = (width - 112) / legend_cols
    for idx, run in enumerate(runs):
        color, dash = PALETTE[idx % len(PALETTE)]
        col = idx % legend_cols
        row = idx // legend_cols
        lx = 56 + col * col_w
        ly = legend_top + row * legend_row_h
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        lines.append(
            f'<line x1="{fmt(lx)}" y1="{ly}" x2="{fmt(lx + 24)}" y2="{ly}" '
            f'stroke="{color}" class="line"{dash_attr}/>'
            f'<text x="{fmt(lx + 32)}" y="{ly + 5}" class="legend">{html.escape(run.name)}</text>'
        )

    # Paneles (Training loss y Validation loss)
    panels = [
        ("Training loss", "train_loss", left_x0, left_x1),
        ("Validation loss", "val_loss", right_x0, right_x1),
    ]

    for panel_title, metric_key, x0, x1 in panels:
        lines.append(f'<text x="{fmt(x0)}" y="{plot_top - 12}" class="panel">{panel_title}</text>')

        # Rejilla horizontal (Y)
        y_val = 0.0
        while y_val <= y_max + 1e-9:
            py = map_y(y_val)
            label_y = fmt(y_val)
            lines.append(
                f'<line x1="{fmt(x0)}" y1="{fmt(py)}" x2="{fmt(x1)}" y2="{fmt(py)}" class="grid"/>'
                f'<text x="{fmt(x0 - 10)}" y="{fmt(py + 4)}" text-anchor="end" class="axis">{label_y}</text>'
            )
            y_val += y_tick

        # Rejilla vertical (X)
        x_val = 0.0
        while x_val <= x_max + 1e-9:
            px = map_x(int(round(x_val)), x0)
            label_x = fmt(x_val / 1000.0) if use_thousands else str(int(round(x_val)))
            lines.append(
                f'<line x1="{fmt(px)}" y1="{plot_top}" x2="{fmt(px)}" y2="{plot_bottom}" class="grid"/>'
                f'<text x="{fmt(px)}" y="{plot_bottom + 22}" text-anchor="middle" class="axis">{label_x}</text>'
            )
            x_val += x_tick

        x_axis_label = "Steps (thousands)" if use_thousands else "Steps"
        lines.append(
            f'<text x="{fmt((x0 + x1) / 2)}" y="{plot_bottom + 48}" text-anchor="middle" '
            f'class="axis">{x_axis_label}</text>'
        )

        # Curvas
        for idx, run in enumerate(runs):
            color, dash = PALETTE[idx % len(PALETTE)]
            dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
            values = run.train_losses if metric_key == "train_loss" else run.val_losses
            pts = " ".join(
                f"{fmt(map_x(s, x0))},{fmt(map_y(v))}" for s, v in zip(run.steps, values)
            )
            samples = " ".join(f"{s},{v:.10g}" for s, v in zip(run.steps, values))
            safe_name = html.escape(run.name, quote=True)
            lines.append(
                f'<polyline points="{pts}" data-series="{safe_name}" data-samples="{samples}" '
                f'stroke="{color}" class="line"{dash_attr}>'
                f'<title>{safe_name} ({metric_key})</title></polyline>'
            )
            # Si solo hay 1 punto todavía, dibujar un círculo visible
            if len(run.steps) == 1:
                cx = fmt(map_x(run.steps[0], x0))
                cy = fmt(map_y(values[0]))
                lines.append(f'<circle cx="{cx}" cy="{cy}" r="3.5" fill="{color}"/>')

    # Capa interactiva de inspección al pasar el ratón
    lines.extend(
        [
            '<g id="point-inspector" visibility="hidden">',
            f'<rect x="{fmt(left_x0)}" y="{plot_top}" width="{fmt(panel_w)}" height="{plot_h}" '
            'fill="transparent" data-inspect="train_loss"/>',
            f'<rect x="{fmt(right_x0)}" y="{plot_top}" width="{fmt(panel_w)}" height="{plot_h}" '
            'fill="transparent" data-inspect="val_loss"/>',
            '<g id="point-tooltip" visibility="hidden" pointer-events="none">',
            '<circle id="point-marker" r="5" fill="#172033" stroke="#ffffff" stroke-width="2"/>',
            '<g id="point-label">',
            '<rect width="230" height="52" rx="6" fill="#172033" fill-opacity="0.92"/>',
            '<text id="point-heading" x="12" y="21" style="font-size:12px;font-weight:650;fill:#ffffff"></text>',
            '<text id="point-value" x="12" y="40" style="font-size:12px;fill:#cbd5e1"></text>',
            "</g></g></g>",
            "<script><![CDATA[",
            "(() => {",
            "  const svg = document.currentScript.ownerSVGElement;",
            "  const find = (id) => svg.querySelector('#' + id);",
            "  const tooltip = find('point-tooltip');",
            "  const marker = find('point-marker');",
            "  const label = find('point-label');",
            "  const heading = find('point-heading');",
            "  const value = find('point-value');",
            "  const panels = Array.from(svg.querySelectorAll('[data-inspect]'));",
            "  const samples = panels.map(() => []);",
            "  for (const curve of svg.querySelectorAll('polyline[data-series]')) {",
            "    const rows = curve.dataset.samples.split(' ');",
            "    const points = curve.points;",
            "    if (!points.numberOfItems) continue;",
            "    const panel = points.getItem(0).x < 600 ? 0 : 1;",
            "    for (let i = 0; i < points.numberOfItems; i++) {",
            "      const { x, y } = points.getItem(i);",
            "      const [step, loss] = rows[i].split(',');",
            "      samples[panel].push({ x, y, step, loss, run: curve.dataset.series, color: curve.getAttribute('stroke') });",
            "    }",
            "  }",
            "  function hidePoint() { tooltip.setAttribute('visibility', 'hidden'); }",
            "  panels.forEach((panel, index) => {",
            "    function inspect(event) {",
            "      const transform = svg.getScreenCTM();",
            "      if (!transform) return;",
            "      const pointer = new DOMPoint(event.clientX, event.clientY).matrixTransform(transform.inverse());",
            "      let closest = null;",
            "      let bestDist = 16 * 16;",
            "      for (const p of samples[index]) {",
            "        const d = (p.x - pointer.x) ** 2 + (p.y - pointer.y) ** 2;",
            "        if (d < bestDist) { closest = p; bestDist = d; }",
            "      }",
            "      if (!closest) { hidePoint(); return; }",
            "      marker.setAttribute('cx', closest.x);",
            "      marker.setAttribute('cy', closest.y);",
            "      marker.setAttribute('fill', closest.color);",
            f"      label.setAttribute('transform', 'translate(' + (closest.x > 945 ? closest.x - 242 : closest.x + 12) + ' ' + (closest.y < {plot_top + 64} ? closest.y + 12 : closest.y - 64) + ')');",
            "      heading.textContent = closest.run + ' · Step ' + Number(closest.step).toLocaleString('en-US');",
            "      value.textContent = panel.dataset.inspect + ': ' + Number(closest.loss).toFixed(6);",
            "      tooltip.setAttribute('visibility', 'visible');",
            "    }",
            "    panel.addEventListener('pointermove', inspect);",
            "    panel.addEventListener('pointerdown', inspect);",
            "    panel.addEventListener('pointerleave', (e) => { if (e.pointerType !== 'touch') hidePoint(); });",
            "    panel.addEventListener('pointercancel', hidePoint);",
            "  });",
            "  find('point-inspector').setAttribute('visibility', 'visible');",
            "})();",
            "]]></script>",
            "</svg>\n",
        ]
    )
    return "\n".join(lines)


def write_svg_atomic(output_path: Path, svg_content: str) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp_path.write_text(svg_content, encoding="utf-8", newline="\n")
    os.replace(tmp_path, output_path)


def dir_signature(history_dir: Path) -> tuple[tuple[str, int, int], ...]:
    if not history_dir.exists():
        return ()
    entries: list[tuple[str, int, int]] = []
    for p in sorted(history_dir.glob("*.csv")):
        try:
            st = p.stat()
            entries.append((p.name, st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    return tuple(entries)


def render_once(history_dir: Path, output_path: Path, title: str) -> int:
    runs = load_all_runs(history_dir)
    if not runs:
        return 0
    svg = build_svg(runs, title)
    write_svg_atomic(output_path, svg)
    return len(runs)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Genera y actualiza training-results.svg desde training-history/*.csv."
    )
    parser.add_argument(
        "--history-dir",
        type=Path,
        default=Path("training-history"),
        help="Directorio con los CSV de entrenamiento (por defecto: training-history)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("training-results.svg"),
        help="Ruta del gráfico SVG de salida (por defecto: training-results.svg)",
    )
    parser.add_argument(
        "--title",
        default="BecquerLM training progress",
        help="Título del gráfico SVG",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Vigila training-history/*.csv y regenera el SVG en tiempo real",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Intervalo de comprobación en segundos en modo --watch (por defecto: 2.0)",
    )
    args = parser.parse_args()

    if not args.watch:
        count = render_once(args.history_dir, args.output, args.title)
        if count == 0:
            print(f"No se encontraron registros válidos en {args.history_dir}/", file=sys.stderr)
            return 1
        print(f"Gráfico generado en {args.output} ({count} series).")
        return 0

    print(
        f"Vigilando '{args.history_dir}/*.csv' cada {args.interval}s -> '{args.output}' "
        "(Ctrl+C para detener)..."
    )
    last_sig: tuple[tuple[str, int, int], ...] | None = None
    try:
        while True:
            sig = dir_signature(args.history_dir)
            if sig != last_sig:
                last_sig = sig
                count = render_once(args.history_dir, args.output, args.title)
                if count > 0:
                    ts = time.strftime("%H:%M:%S")
                    print(f"[{ts}] Actualizado {args.output} ({count} series)")
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nWatcher detenido.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
