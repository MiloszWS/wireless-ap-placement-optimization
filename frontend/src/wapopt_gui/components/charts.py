"""Pure analysis of summary.csv rows and Plotly figures for the results screen."""

from __future__ import annotations

import html
import json
import math
import re
import textwrap
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

import plotly.graph_objects as go
from plotly.colors import qualitative
from plotly.subplots import make_subplots

from wapopt_gui import texts

_STATUSES = {"optimal", "feasible", "no_solution", "infeasible", "timeout", "error"}
_METRICS = {"cost", "n_active", "runtime_s", "gap_pct", "valid"}


@dataclass(frozen=True)
class AlgorithmCard:
    algorithm: str
    observed_instances: int
    runs: int
    valid: int
    failures: int
    missing: int
    valid_pct: float | None
    median_cost: float | None
    cost_samples: int
    median_runtime_s: float | None
    runtime_samples: int
    timeouts: int


@dataclass(frozen=True)
class ResultsAnalysis:
    algorithms: tuple[str, ...]
    instances: dict[str, dict[str, dict[str, Any]]]
    common_keys: frozenset[str]
    cards: tuple[AlgorithmCard, ...]
    unidentified_rows: int
    ambiguous_instances: int


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _valid(row: Mapping[str, Any]) -> bool | None:
    value = row.get("valid")
    if value is True or value == "True":
        cost = _number(row.get("cost"))
        if row.get("status") in _STATUSES and cost is not None and cost >= 0:
            return True
        return None
    if value is False or value == "False":
        return False
    return None


def _value(row: Mapping[str, Any], metric: str) -> float | None:
    if metric != "runtime_s" and _valid(row) is not True:
        return None
    if metric == "runtime_s" and row.get("status") not in _STATUSES - {"timeout"}:
        return None
    result = _number(row.get(metric))
    if result is not None and metric in {"cost", "n_active", "runtime_s"} and result < 0:
        return None
    return result


def _quartiles(values: Sequence[float]) -> tuple[float, float, float]:
    ordered = sorted(values)
    result = []
    for fraction in (0.25, 0.5, 0.75):
        position = (len(ordered) - 1) * fraction
        left = int(position)
        weight = position - left
        right = min(left + 1, len(ordered) - 1)
        result.append(ordered[left] * (1 - weight) + ordered[right] * weight)
    return result[0], result[1], result[2]


def analyze_results(
    rows: Sequence[Mapping[str, Any]], algorithms: Sequence[str],
) -> ResultsAnalysis:
    """Analyze one experiment's CSV rows. Missing algorithms are explicit, not successes.

    Only instance_key identifies an instance; legacy rows without it are excluded.
    Duplicate runs or conflicting instance metadata quarantine the whole instance.
    """
    selected = tuple(dict.fromkeys(algorithms))
    sweep_fields = sorted({key for row in rows for key in row if key.startswith("sweep_")})
    fields = ("instance_id", "scenario", "distribution", "seed", "n", "m",
              "density_per_100m2", *sweep_fields)
    instances: dict[str, dict[str, dict[str, Any]]] = {}
    metadata: dict[str, tuple[Any, ...]] = {}
    bad: set[str] = set()
    unidentified = 0
    for source in rows:
        algorithm = source.get("algorithm")
        if algorithm not in selected:
            continue
        key = source.get("instance_key")
        if not isinstance(key, str) or not key.strip():
            unidentified += 1
            continue
        row = dict(source)
        signature = tuple(str(row.get(field) or "") for field in fields)
        if key in metadata and metadata[key] != signature:
            bad.add(key)
        metadata[key] = signature
        runs = instances.setdefault(key, {})
        if algorithm in runs:
            bad.add(key)
        runs[algorithm] = row
    for key in bad:
        instances.pop(key, None)

    common = frozenset(
        key for key, runs in instances.items()
        if selected and all(a in runs and _valid(runs[a]) is True for a in selected)
    )
    # A missing metric in one method must not change the comparison population.
    cost_keys = {key for key in common
                 if all(_value(instances[key][a], "cost") is not None for a in selected)}
    cards = []
    for algorithm in selected:
        rows_for_algorithm = [runs[algorithm] for runs in instances.values()
                              if algorithm in runs]
        valid = sum(_valid(row) is True for row in rows_for_algorithm)
        failures = sum(_valid(row) is False for row in rows_for_algorithm)
        costs = [_value(instances[key][algorithm], "cost") for key in cost_keys]
        runtimes = [_value(row, "runtime_s") for row in rows_for_algorithm]
        costs = [v for v in costs if v is not None]
        runtimes = [v for v in runtimes if v is not None]
        total = len(instances)
        cards.append(AlgorithmCard(
            algorithm, total, len(rows_for_algorithm), valid, failures,
            total - valid - failures,
            100 * valid / total if total and not unidentified and not bad else None,
            _quartiles(costs)[1] if costs else None, len(costs),
            _quartiles(runtimes)[1] if runtimes else None, len(runtimes),
            sum(row.get("status") == "timeout" for row in rows_for_algorithm),
        ))
    return ResultsAnalysis(selected, instances, common, tuple(cards), unidentified, len(bad))


def _format(value: float | int | None) -> str:
    if value is None:
        return "—"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _axis_value(value: Any) -> float | str | None:
    if value is None or str(value).strip() == "":
        return None
    number = _number(value)
    return number if number is not None else _escape(value)


def _axis_sort(value: float | str) -> tuple:
    if not isinstance(value, str):
        return (0, value)
    parts = re.split(r"(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", value)
    def numeric(part: str) -> tuple:
        try:
            return (1, Decimal(part), part)
        except InvalidOperation:
            return (2, part)
    return (1, tuple(numeric(part) if index % 2 else (0, part)
                     for index, part in enumerate(parts)))


def _conditions(row: Mapping[str, Any], x: str) -> tuple[tuple[str, str], ...]:
    fields = ["scenario"]
    axis_sweeps = {
        "n": {"sweep_users.count.n", "sweep_users.count.density_per_100m2"},
        "m": {"sweep_candidates.placement.count", "sweep_candidates.placement.spacing_m",
              "sweep_candidates.placement.rows", "sweep_candidates.placement.cols"},
    }
    if (x == "m" and "sweep_candidates.placement.rows" in row
            and "sweep_candidates.placement.cols" in row):
        axis_sweeps["m"].remove("sweep_candidates.placement.rows")
    fields += sorted(k for k in row if k.startswith("sweep_")
                     and k != x and k != "sweep_users.distribution.mode"
                     and k not in axis_sweeps.get(x, set()))
    if x == "n":
        fields.append("m")
    elif x == "m":
        fields.append("n")
    conditions = []
    object_sweep = {"n": ("sweep_users.count", {"n", "density_per_100m2"}),
                    "m": ("sweep_candidates.placement",
                          {"count", "spacing_m", "rows", "cols"})}
    for field in fields:
        value = row.get(field) or ""
        if x in object_sweep and field == object_sweep[x][0]:
            try:
                obj = json.loads(value)
                if isinstance(obj, dict):
                    # Preserve which kind of count/grid override was used: equal
                    # n or m alone does not make different placement modes equivalent.
                    axis_fields = object_sweep[x][1].copy()
                    if x == "m" and "rows" in obj and "cols" in obj:
                        axis_fields.remove("rows")
                    obj = {key: (texts.CHART["axis_variable"] if key in axis_fields else item)
                           for key, item in obj.items()}
                    value = json.dumps(obj, sort_keys=True, ensure_ascii=False)
            except (TypeError, ValueError, RecursionError):
                pass
        conditions.append((field, str(value)))
    return tuple(conditions)


def _panel_title(distribution: str, conditions: tuple[tuple[str, str], ...]) -> str:
    label = texts.CHART.get(distribution, distribution)
    parts = [f'{texts.CHART["distribution"]}: {_escape(label)}']
    parts.extend(f'{_escape(texts.CHART.get(key, key))}: {_escape(value)}'
                 for key, value in conditions if value)
    return " · ".join(parts)


def results_figure(
    analysis: ResultsAnalysis, *, x: str, metric: str,
    kind: str = "line", log_time: bool = False,
) -> go.Figure:
    """Return a figure; kind is line, box, bar (valid), or failure (valid)."""
    if x not in {"n", "m"} and not x.startswith("sweep_"):
        raise ValueError(texts.CHART["axis_invalid"])
    if (metric not in _METRICS or kind not in {"line", "box", "bar", "failure"}
            or (metric == "valid") != (kind in {"bar", "failure"})):
        raise ValueError(texts.CHART["metric_invalid"])
    if log_time and metric != "runtime_s":
        raise ValueError(texts.CHART["log_invalid"])

    # Each bucket is a set of actual instance keys, not a count of rows.
    panels: dict[tuple, dict[Any, list[str]]] = defaultdict(lambda: defaultdict(list))
    unplotted = 0
    for key, runs in analysis.instances.items():
        row = next(iter(runs.values()))
        axis = _axis_value(row.get(x))
        distribution = row.get("distribution")
        if (axis is None or not distribution
                or (x in {"n", "m"} and (not isinstance(axis, float) or axis < 0))):
            unplotted += 1
            continue
        panels[(str(distribution), _conditions(row, x))][axis].append(key)

    panel_keys = sorted(panels)
    panel_count = max(1, len(panel_keys))
    fig = make_subplots(rows=panel_count, cols=1,
                        vertical_spacing=0.3 / panel_count,
                        subplot_titles=[_panel_title(*panel) for panel in panel_keys])
    colors = qualitative.Plotly
    plotted = False
    legends: set[str] = set()
    for panel_index, panel in enumerate(panel_keys, 1):
        buckets = panels[panel]
        xs = sorted(buckets, key=_axis_sort)
        for index, algorithm in enumerate(analysis.algorithms):
            color = colors[index % len(colors)]
            display_algorithm = _escape(algorithm)
            plot_x, ys, lower, upper, low_fence, high_fence, hover = (
                [], [], [], [], [], [], []
            )
            for axis in xs:
                keys = buckets[axis]
                runs = [analysis.instances[key].get(algorithm) for key in keys]
                valid = sum(row is not None and _valid(row) is True for row in runs)
                failed = sum(row is not None and _valid(row) is False for row in runs)
                missing = len(keys) - valid - failed
                if metric == "valid":
                    if analysis.unidentified_rows or analysis.ambiguous_instances or unplotted:
                        continue
                    count = valid if kind == "bar" else failed
                    value = 100 * count / len(keys)
                    plot_x.append(axis)
                    ys.append(value)
                    hover.append([_format(value), len(keys), valid, failed, missing,
                                  _format(axis) if isinstance(axis, float) else axis])
                    continue
                eligible = keys
                if metric in {"cost", "gap_pct"}:
                    eligible = [key for key in keys if key in analysis.common_keys
                                and all(_value(analysis.instances[key][a], metric) is not None
                                        for a in analysis.algorithms)]
                values = [_value(analysis.instances[key][algorithm], metric)
                          for key in eligible if algorithm in analysis.instances[key]]
                values = [v for v in values if v is not None and (not log_time or v > 0)]
                if not values:
                    continue
                q1, med, q3 = _quartiles(values)
                plot_x.append(axis)
                ys.append(med)
                lower.append(q1)
                upper.append(q3)
                inside = [v for v in values
                          if q1 - 1.5 * (q3 - q1) <= v <= q3 + 1.5 * (q3 - q1)]
                low_fence.append(min(inside))
                high_fence.append(max(inside))
                hover.append([_format(med), _format(q1), _format(q3), len(values),
                              len(keys) - len(values), len(keys),
                              _format(axis) if isinstance(axis, float) else axis])
            if not plot_x:
                continue
            plotted = True
            base = dict(name=display_algorithm, legendgroup=display_algorithm,
                        showlegend=algorithm not in legends, marker_color=color)
            legends.add(algorithm)
            if metric == "valid":
                template = (f'{_escape(texts.CHART.get(x, x))}: %{{customdata[5]}}<br>'
                            f'{texts.CHART["total"]}: %{{customdata[1]}}<br>'
                            f'{texts.CHART["valid_count"]}: %{{customdata[2]}}<br>'
                            f'{texts.CHART["failure_count"]}: %{{customdata[3]}}<br>'
                            f'{texts.CHART["missing_count"]}: %{{customdata[4]}}<br>'
                            f'{texts.CHART[kind if kind == "failure" else "valid"]}: '
                            '%{customdata[0]}%<extra>%{fullData.name}</extra>')
                fig.add_trace(go.Bar(x=plot_x, y=ys, customdata=hover,
                                     hovertemplate=template, **base), row=panel_index, col=1)
            else:
                template = (f'{_escape(texts.CHART.get(x, x))}: %{{customdata[6]}}<br>'
                            f'{texts.CHART["median"]}: %{{customdata[0]}}<br>'
                            f'{texts.CHART["q1"]}: %{{customdata[1]}}<br>'
                            f'{texts.CHART["q3"]}: %{{customdata[2]}}<br>'
                            f'{texts.CHART["samples"]}: %{{customdata[3]}}<br>'
                            f'{texts.CHART["missing_values"]}: %{{customdata[4]}}<br>'
                            f'{texts.CHART["total"]}: %{{customdata[5]}}'
                            '<extra>%{fullData.name}</extra>')
                if kind == "line":
                    fig.add_trace(go.Scatter(x=plot_x, y=lower, mode="lines",
                                             line={"width": 0, "color": color},
                                             hoverinfo="skip", showlegend=False),
                                  row=panel_index, col=1)
                    fig.add_trace(go.Scatter(x=plot_x, y=upper, mode="lines",
                                             line={"width": 0, "color": color},
                                             fill="tonexty", opacity=0.2,
                                             hoverinfo="skip", showlegend=False),
                                  row=panel_index, col=1)
                    fig.add_trace(go.Scatter(x=plot_x, y=ys, mode="lines+markers",
                                             line={"color": color}, customdata=hover,
                                             hovertemplate=template, **base),
                                  row=panel_index, col=1)
                else:
                    # Precomputed quartiles use the same linear interpolation as the line.
                    fig.add_trace(go.Box(x=plot_x, q1=lower, median=ys, q3=upper,
                                         lowerfence=low_fence, upperfence=high_fence,
                                         customdata=hover, hovertemplate=template, **base),
                                  row=panel_index, col=1)
        fig.update_xaxes(title_text=_escape(texts.CHART.get(x, x)),
                         categoryorder="array" if all(isinstance(v, str) for v in xs) else None,
                         categoryarray=xs if all(isinstance(v, str) for v in xs) else None,
                         row=panel_index, col=1)
        fig.update_yaxes(title_text=texts.CHART["failure" if kind == "failure" else metric],
                         type="log" if log_time else "linear",
                         range=[0, 100] if metric == "valid" else None,
                         row=panel_index, col=1)
    notes = [texts.CHART["coverage"], texts.CHART["excluded"].format(
        unidentified=analysis.unidentified_rows, ambiguous=analysis.ambiguous_instances,
        unplotted=unplotted), texts.CHART["conditions"]]
    if analysis.unidentified_rows or analysis.ambiguous_instances or (
        metric == "valid" and unplotted
    ):
        notes.append(texts.CHART["rate_unavailable"])
    if metric in {"cost", "gap_pct"}:
        notes.append(texts.CHART["common"])
    if log_time:
        notes.append(texts.CHART["log_note"])
    if not plotted:
        notes.append(texts.CHART["no_data"])
    lines = [line for note in notes for line in textwrap.wrap(note, width=38)]
    bottom_margin = 80 + 15 * len(lines)
    fig.update_layout(barmode="group", boxmode="group", meta={"notes": notes},
                      height=300 * panel_count + 60 + bottom_margin,
                      margin={"b": bottom_margin})
    fig.add_annotation(text="<br>".join(lines), x=0, y=0, xref="paper",
                       yref="paper", xshift=-40, yshift=-70, xanchor="left", yanchor="top",
                       font={"size": 11}, showarrow=False, align="left")
    return fig
