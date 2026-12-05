"""Plotly representation of an instance and, optionally, a checked solution."""

from collections import defaultdict
from typing import Any

import plotly.graph_objects as go

from wapopt_gui import texts


def instance_figure(
    instance: dict[str, Any], result: dict[str, Any] | None = None,
    *, show_ranges: bool = False,
) -> go.Figure:
    figure = go.Figure()
    users = instance["users"]
    candidates = instance["candidates"]
    groups: dict[Any, list[dict]] = defaultdict(list)
    for user in users:
        groups[user["cluster"]].append(user)
    for cluster, points in groups.items():
        figure.add_scatter(
            x=[p["x_m"] for p in points], y=[p["y_m"] for p in points],
            mode="markers", name=texts.UI["background"] if cluster is None
            else texts.UI["cluster_name"].format(number=cluster + 1),
            marker={"size": [max(5, min(25, 4 + p["demand_mbps"])) for p in points]},
            text=[f'{p["id"]}: {p["demand_mbps"]} Mb/s' for p in points],
            hovertemplate="%{text}<extra></extra>",
        )
    types: dict[str, list[dict]] = defaultdict(list)
    for candidate in candidates:
        types[candidate["type"] or "AP"].append(candidate)
    symbols = ("diamond", "square", "triangle-up", "cross", "star")
    for index, (name, points) in enumerate(types.items()):
        figure.add_scatter(
            x=[p["x_m"] for p in points], y=[p["y_m"] for p in points],
            mode="markers", name=name, marker={"symbol": symbols[index % len(symbols)],
                                               "size": 10},
            text=[f'{p["id"]}: {p["radius_m"]} m, {p["capacity_mbps"]} Mb/s'
                  for p in points],
            hovertemplate="%{text}<extra></extra>",
        )
    centers = instance["metadata"]["cluster_centers"]
    if centers:
        figure.add_scatter(x=[p[0] for p in centers], y=[p[1] for p in centers],
                           mode="markers", name=texts.UI["centers_layer"],
                           marker={"symbol": "x", "size": 12})
    if show_ranges:
        for p in candidates:
            r = p["radius_m"]
            figure.add_shape(type="circle", x0=p["x_m"] - r, x1=p["x_m"] + r,
                             y0=p["y_m"] - r, y1=p["y_m"] + r,
                             line={"width": 1, "color": "rgba(80,80,80,0.3)"})
    if result and result.get("solution"):
        solution = result["solution"]
        by_user = {p["id"]: p for p in users}
        by_candidate = {p["id"]: p for p in candidates}
        xs, ys = [], []
        for user_id, candidate_id in solution["assignment"].items():
            u, c = by_user[user_id], by_candidate[candidate_id]
            xs.extend((u["x_m"], c["x_m"], None))
            ys.extend((u["y_m"], c["y_m"], None))
        figure.add_scatter(x=xs, y=ys, mode="lines", name=texts.UI["assignment_layer"],
                           line={"width": 1, "color": "gray"}, hoverinfo="skip")
        active = [by_candidate[key] for key in solution["active"]]
        loads = result["validation"]["loads_mbps"]
        figure.add_scatter(
            x=[p["x_m"] for p in active], y=[p["y_m"] for p in active],
            mode="markers", name=texts.UI["active_layer"],
            marker={"symbol": "diamond", "size": 15,
                    "color": [loads.get(p["id"], 0) / p["capacity_mbps"]
                              for p in active], "cmin": 0, "cmax": 1,
                    "colorscale": "RdYlGn_r", "showscale": True},
            text=[p["id"] + "<br>" + texts.UI["load_hover"].format(
                load=loads.get(p["id"], 0), capacity=p["capacity_mbps"],
                percent=round(100 * loads.get(p["id"], 0) / p["capacity_mbps"], 1),
                bar="█" * min(10, max(0, round(
                    10 * loads.get(p["id"], 0) / p["capacity_mbps"])))
                    + "░" * (10 - min(10, max(0, round(
                        10 * loads.get(p["id"], 0) / p["capacity_mbps"])))))
                for p in active],
            hovertemplate="%{text}<extra></extra>",
        )
    area = instance["area"]
    figure.update_layout(xaxis={"title": texts.UI["axis_x"], "range": [0, area["width_m"]],
                                "constrain": "domain"},
                         yaxis={"title": texts.UI["axis_y"], "range": [0, area["height_m"]],
                                "scaleanchor": "x", "scaleratio": 1, "constrain": "domain"},
                         legend={"orientation": "h", "x": 0, "y": 1.02,
                                 "xanchor": "left", "yanchor": "bottom"},
                         dragmode="pan", margin={"l": 40, "r": 20, "t": 80, "b": 40})
    return figure
