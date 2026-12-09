from base64 import b64encode
from io import BytesIO
from threading import Lock

from matplotlib import rc_context
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator

from .analysis import DETAILS, bucket, bucket_label


_render_lock = Lock()


def format_kwh(value):
    return (f"{value:.2e}" if abs(value) >= 10**9 else f"{value:.2f}").replace(".", ",")


def period_title(period, label=""):
    return f"{label}{period.start} — {period.end} (UTC)"


def summary_metrics(summary, compare=False):
    metrics = []
    if compare:
        metrics.append(("Длительность", f"{summary.expected_hours // 24} дн."))
    metrics.extend([
        ("Сумма", f"{format_kwh(summary.total)} кВт⋅ч" if summary.total is not None else "Недоступна"),
        ("Покрытие", f"{summary.measured_hours} из {summary.expected_hours} часов"),
        ("Среднее за измеренный час", f"{format_kwh(summary.mean)} кВт⋅ч" if summary.mean is not None else "Недоступно"),
    ])
    return metrics


def difference_label(comparison):
    delta, percent = comparison
    if delta is None:
        return "Недоступна"
    label = f"{format_kwh(delta)} кВт⋅ч"
    return f"{label} ({format_kwh(percent)} %)" if percent is not None else label


def draw_chart(axes, summary, period, detail):
    start = bucket(period.start, detail)
    end = bucket(period.end, detail, 23)
    span = end - start
    totals = summary.groups["sum"]
    offsets = totals.index - start
    scale = max(float(totals.max()), 1.0)
    heights = totals / scale
    if len(totals) <= 100:
        axes.bar(offsets, heights, width=0.68, color="#245ba7")
    else:
        axes.vlines(offsets, 0, heights, colors="#245ba7", linewidth=1)
    zero_offsets = offsets[totals == 0]
    axes.scatter(zero_offsets, [0] * len(zero_offsets), color="#245ba7", s=18, zorder=3, clip_on=False)
    if span < 12:
        for x, y, value in zip(offsets, heights, totals):
            axes.annotate(format_kwh(value), (x, y), xytext=(0, 5), textcoords="offset points", ha="center")
        axes.set_xticks(range(span + 1))
    else:
        axes.xaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    axes.xaxis.set_major_formatter(FuncFormatter(
        lambda offset, _: bucket_label(start + int(offset), detail) if 0 <= offset <= span else ""
    ))
    if detail == "hour" or span >= 6:
        axes.tick_params(axis="x", labelrotation=30)
    axes.yaxis.set_major_formatter(FuncFormatter(
        lambda value, _: f"{value * scale:.4g}".replace(".", ",")
    ))
    axes.set_xlim(-0.65, span + 0.65)
    axes.set_ylim(0, 1.15)
    axes.set_ylabel("кВт⋅ч")
    axes.set_axisbelow(True)
    axes.grid(axis="y", alpha=0.22)


def render_chart(summary, period, detail):
    with _render_lock:
        figure = Figure(figsize=(9, 3.4), dpi=120, layout="constrained", facecolor="#fbfcfe")
        canvas = FigureCanvasAgg(figure)
        draw_chart(figure.subplots(), summary, period, detail)
        output = BytesIO()
        canvas.print_png(output)
    return b64encode(output.getvalue()).decode("ascii")


def render_report(results, detail, comparison, format):
    with _render_lock, rc_context({"font.family": "DejaVu Sans", "pdf.fonttype": 42}):
        height_ratios = [0.75]
        for _, summary in results:
            height_ratios.extend([0.9, 3.0 if summary.measured_hours else 0.65])
        if comparison is not None:
            height_ratios.append(0.55)
        figure = Figure(figsize=(10.5, sum(height_ratios) + 0.55), dpi=150,
                        layout="constrained", facecolor="#fbfcfe")
        canvas = FigureCanvasAgg(figure)
        grid = figure.add_gridspec(len(height_ratios), 1, height_ratios=height_ratios)
        header = figure.add_subplot(grid[0])
        header.set_axis_off()
        header.text(0.02, 0.67, "Энергопотребление", fontsize=19, weight="bold", color="#16263b")
        header.text(0.02, 0.16, f"Детализация: {DETAILS[detail]}   ·   Единицы: кВт⋅ч", fontsize=11)
        for i, (period, summary) in enumerate(results):
            label = ("Период A · " if i == 0 else "Период B · ") if comparison is not None else ""
            info = figure.add_subplot(grid[2 * i + 1])
            info.set_axis_off()
            info.text(0.02, 0.75, period_title(period, label), fontsize=13, weight="bold")
            metrics = [f"{key}: {value}" for key, value in summary_metrics(summary, comparison is not None)]
            lines = ["   ·   ".join(metrics[:-1]), metrics[-1]]
            info.text(0.02, 0.12, "\n".join(lines), fontsize=10.5, linespacing=1.4)
            axes = figure.add_subplot(grid[2 * i + 2])
            if summary.measured_hours:
                draw_chart(axes, summary, period, detail)
            else:
                axes.set_axis_off()
                axes.text(0.02, 0.5, "Нет данных за выбранные даты.", fontsize=11)
        if comparison is not None:
            footer = figure.add_subplot(grid[-1])
            footer.set_axis_off()
            footer.text(0.02, 0.25, f"Разница B − A: {difference_label(comparison)}", fontsize=13, weight="bold")
        output = BytesIO()
        canvas.print_figure(output, format=format)
        return output.getvalue()
