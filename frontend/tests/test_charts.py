import copy
import html
import json

import pytest

from wapopt.experiments import run_experiment
from wapopt_gui.components.charts import analyze_results, results_figure
from wapopt_gui.services.results_repository import ResultsRepository
from wapopt_gui.services.results_view import condition_groups
from wapopt_gui.state.presets import network_preset


def row(key, algorithm, **changes):
    data = {
        "instance_key": key, "instance_id": "same-id", "algorithm": algorithm,
        "scenario": "micro", "distribution": "uniform", "seed": key,
        "n": "10", "m": "3", "density_per_100m2": "1",
        "sweep_area": "30x20", "status": "feasible", "valid": "True",
        "cost": "10", "gap_pct": "5", "n_active": "2", "runtime_s": "1",
    }
    data.update(changes)
    return data


def traces(figure, kind):
    return [trace for trace in figure.data if trace.type == kind
            and trace.showlegend is not False]


def test_common_keys_missing_method_invalid_timeout_and_cards():
    rows = [
        row("a", "exact", cost="2", gap_pct="0"),
        row("a", "greedy", cost="3", gap_pct="50"),
        row("b", "exact", cost="1"),
        row("c", "exact", cost="100"),
        row("c", "greedy", valid="False", status="no_solution", cost="", n_active="0"),
        row("d", "exact", status="timeout", valid="False", cost="", runtime_s="999"),
        row("d", "greedy", cost="4", runtime_s="4"),
    ]
    snapshot = copy.deepcopy(rows)
    analysis = analyze_results(rows, ["exact", "greedy"])
    assert rows == snapshot
    assert analysis.common_keys == {"a"}
    exact, greedy = analysis.cards
    assert (exact.runs, exact.valid, exact.failures, exact.missing) == (4, 3, 1, 0)
    assert (greedy.runs, greedy.valid, greedy.failures, greedy.missing) == (3, 2, 1, 1)
    assert greedy.valid_pct == 50 and exact.median_cost == 2 and greedy.median_cost == 3
    assert exact.timeouts == 1 and exact.median_runtime_s == 1
    cost = results_figure(analysis, x="n", metric="cost")
    assert [list(t.y) for t in traces(cost, "scatter")] == [[2], [3]]
    gap = results_figure(analysis, x="n", metric="gap_pct", kind="box")
    assert [list(t.median) for t in traces(gap, "box")] == [[0], [50]]
    validity = results_figure(analysis, x="n", metric="valid", kind="bar")
    failure = results_figure(analysis, x="n", metric="valid", kind="failure")
    assert [list(t.y) for t in traces(validity, "bar")] == [[75], [50]]
    assert [list(t.y) for t in traces(failure, "bar")] == [[25], [25]]
    assert list(validity.data[1].customdata[0][1:5]) == [4, 2, 1, 1]
    runtime = results_figure(analysis, x="n", metric="runtime_s", log_time=True)
    assert runtime.layout.yaxis.type == "log"
    assert list(traces(runtime, "scatter")[0].y) == [1]


def test_same_instance_id_does_not_merge_keys_or_fill_missing_algorithms():
    analysis = analyze_results(
        [row("first", "exact"), row("second", "greedy")], ["exact", "greedy"])
    assert not analysis.common_keys
    assert [card.valid_pct for card in analysis.cards] == [50, 50]
    assert not results_figure(analysis, x="n", metric="cost").data


def test_quartiles_singleton_missing_gap_and_log_zero():
    rows = []
    for i, cost in enumerate((1, 2, 3, 4)):
        rows.append(row(str(i), "exact", cost=str(cost), runtime_s=str(i)))
        rows.append(row(str(i), "greedy", cost=str(cost * 2),
                        gap_pct="" if i == 0 else "5", runtime_s=str(i)))
    rows += [row("single", "exact", n="20", cost="8"),
             row("single", "greedy", n="20", cost="9")]
    analysis = analyze_results(rows, ["exact", "greedy"])
    line = results_figure(analysis, x="n", metric="cost")
    exact = traces(line, "scatter")[0]
    assert list(exact.x) == [10, 20]
    assert list(exact.y) == [2.5, 8]
    assert list(exact.customdata[0][:4]) == ["2,50", "1,75", "3,25", 4]
    assert list(exact.customdata[1][:4]) == ["8,00", "8,00", "8,00", 1]
    boxes = traces(results_figure(analysis, x="n", metric="cost", kind="box"), "box")
    assert list(boxes[0].q1) == [1.75, 8]
    assert list(boxes[0].q3) == [3.25, 8]
    assert list(boxes[0].lowerfence) == [1, 8]
    assert list(boxes[0].upperfence) == [4, 8]
    gaps = traces(results_figure(analysis, x="n", metric="gap_pct"), "scatter")
    assert gaps[0].customdata[0][3:5] == [3, 1]
    runtime = traces(results_figure(analysis, x="n", metric="runtime_s",
                                    log_time=True), "scatter")
    assert runtime[0].customdata[0][3:5] == [3, 1]
    assert "Mediana" in exact.hovertemplate and "%{customdata[6]}" in exact.hovertemplate


def test_distribution_sweep_and_axes_panels():
    rows = []
    for distribution in ("uniform", "clustered"):
        for area, n in (("30x20", "10"), ("50x40", "20")):
            for algorithm in ("exact", "greedy"):
                key = f"{distribution}-{area}"
                rows.append(row(key, algorithm, distribution=distribution,
                                sweep_area=area, n=n))
    analysis = analyze_results(rows, ["exact", "greedy"])
    fig = results_figure(analysis, x="sweep_area", metric="n_active", kind="box")
    assert len(fig.data) == 4
    assert {trace.xaxis for trace in fig.data} == {"x", "x2"}
    assert set(fig.data[0].x) == {"30x20", "50x40"}
    titles = [a.text for a in fig.layout.annotations]
    assert len(titles) == 3  # two panel titles, plus exactly one notes annotation
    assert any("Skupiska" in title for title in titles)
    assert any("Równomierny" in title for title in titles)
    assert results_figure(analysis, x="m", metric="runtime_s").data


def test_axis_n_varies_with_sweep_and_other_conditions_stay_separate():
    rows = [row(str(n), "exact", n=str(n), **{"sweep_users.count.n": str(n)})
            for n in (10, 20)]
    fig = results_figure(analyze_results(rows, ["exact"]), x="n", metric="cost")
    assert list(traces(fig, "scatter")[0].x) == [10, 20]
    rows[1]["sweep_area"] = "50x40"
    fig = results_figure(analyze_results(rows, ["exact"]), x="n", metric="cost")
    assert {t.xaxis for t in fig.data} == {"x", "x2"}


def test_unknown_missing_duplicate_and_conflicting_rows_are_not_successes():
    rows = [row("", "exact"), row("unknown", "exact", valid="maybe"),
            row("duplicate", "exact"), row("duplicate", "exact"),
            row("conflict", "exact"), row("conflict", "greedy", n="20"),
            row("unplotted", "exact", distribution="")]
    analysis = analyze_results(rows, ["exact", "greedy"])
    assert analysis.unidentified_rows == 1 and analysis.ambiguous_instances == 2
    assert not analysis.common_keys
    assert analysis.cards[0].valid_pct is None
    assert analysis.cards[0].missing == 1
    fig = results_figure(analysis, x="n", metric="valid", kind="bar")
    assert not fig.data
    assert "instancje: 2" in fig.layout.meta["notes"][1]
    assert "rozkładu: 1" in fig.layout.meta["notes"][1]
    assert any("Odsetki niedostępne" in note for note in fig.layout.meta["notes"])


def test_unknown_validation_or_status_is_not_a_valid_result():
    rows = [row("a", "exact", status="unfinished"),
            row("b", "exact", cost=""),
            row("c", "exact", valid="maybe"),
            row("d", "exact", valid="False", status="error")]
    analysis = analyze_results(rows, ["exact"])
    card = analysis.cards[0]
    assert (card.valid, card.failures, card.missing, card.valid_pct) == (0, 1, 3, 0)
    assert not analysis.common_keys
    bar = results_figure(analysis, x="n", metric="valid", kind="bar").data[0]
    assert list(bar.customdata[0][1:5]) == [4, 0, 1, 3]


def test_missing_grouping_fields_suppress_rates():
    rows = [row("a", "exact"), row("b", "exact", valid="False", distribution="")]
    analysis = analyze_results(rows, ["exact"])
    assert analysis.cards[0].valid_pct == 50
    figure = results_figure(analysis, x="n", metric="valid", kind="bar")
    assert not figure.data
    assert any("Odsetki niedostępne" in note for note in figure.layout.meta["notes"])


def test_large_finite_values_do_not_overflow_statistics():
    rows = [row("a", "exact", cost="1e308"),
            row("b", "exact", cost="1e308")]
    analysis = analyze_results(rows, ["exact"])
    assert analysis.cards[0].median_cost == 1e308
    fig = results_figure(analysis, x="n", metric="cost", kind="box")
    assert list(fig.data[0].median) == [1e308]
    fig.to_json()


def test_empty_and_bad_arguments_and_markup():
    analysis = analyze_results([], ["exact"])
    assert analysis.cards[0].valid_pct is None
    for metric, kind in (("cost", "line"), ("gap_pct", "box"), ("valid", "bar"),
                         ("valid", "failure")):
        fig = results_figure(analysis, x="sweep_area", metric=metric, kind=kind)
        assert not fig.data and "Brak danych" in fig.layout.meta["notes"][-1]
        fig.to_json()
    with pytest.raises(ValueError):
        results_figure(analysis, x="seed", metric="cost")
    with pytest.raises(ValueError):
        results_figure(analysis, x="n", metric="valid")
    with pytest.raises(ValueError):
        results_figure(analysis, x="n", metric="cost", log_time=True)
    data = [row("a", "<script>", scenario="<script>", sweep_area="<script>")]
    fig = results_figure(analyze_results(data, ["<script>"]), x="sweep_area",
                         metric="cost")
    assert "<script>" not in fig.to_json()


def test_actual_summary_through_repository(tmp_path):
    config = network_preset("micro").to_dict()
    config["users"]["count"] = {"mode": "fixed", "n": 2}
    config["candidates"] = {"placement": {"mode": "grid", "rows": 1, "cols": 2},
                            "radius_m": 1000, "capacity_mbps": 1000, "cost": 1}
    experiment = {"name": "charts", "base_scenario": config,
                  "seeds": {"start": 0, "count": 1},
                  "sweep": {"area": [{"width_m": 30, "height_m": 20},
                                     {"width_m": 40, "height_m": 30}]},
                  "algorithms": [{"name": "exact"}, {"name": "greedy"}]}
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(experiment), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    result = ResultsRepository(tmp_path).read(summary.parent)
    analysis = analyze_results(result.rows, ["exact", "greedy"])
    assert len(analysis.common_keys) == 2
    assert all(card.valid_pct == 100 for card in analysis.cards)
    fig = results_figure(analysis, x="sweep_area", metric="cost")
    assert set(traces(fig, "scatter")[0].x) == {"30x20", "40x30"}


@pytest.mark.parametrize(("parameter", "values", "axis", "expected"), [
    ("users", ["2", "10"], "n", [2, 10]),
    ("density", ["0.2", "0.8"], "n", None),
    ("candidates", ["2", "10"], "m", [2, 10]),
    ("spacing", ["5", "20"], "m", None),
])
def test_editor_object_sweeps_in_real_summary(tmp_path, parameter, values, axis, expected):
    from wapopt_gui.state.experiment_editor import ExperimentEditor

    base = network_preset("micro").to_dict()
    base["users"]["count"] = {"mode": "fixed", "n": 2}
    base["candidates"] = {"placement": {"mode": "grid", "rows": 1, "cols": 2},
                          "radius_m": 1000, "capacity_mbps": 1000, "cost": 1}
    editor = ExperimentEditor(parameter=parameter, values=values, seed_count=1)
    config = editor.to_dict(base, source_dir=tmp_path)
    path = tmp_path / "experiment.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    summary = run_experiment(path, tmp_path / "results")
    repo = ResultsRepository(tmp_path)
    result = repo.read(summary.parent)
    groups = condition_groups(result, repo)
    assert len(groups) == 1
    analysis = analyze_results(next(iter(groups.values())), ["greedy"])
    line = traces(results_figure(analysis, x=axis, metric="cost"), "scatter")
    assert len(line) == 1
    assert len(line[0].x) == 2
    if expected:
        assert list(line[0].x) == expected
    sweep_axis = "sweep_" + next(iter(config["sweep"]))
    sweep_line = traces(results_figure(analysis, x=sweep_axis, metric="cost"), "scatter")
    assert [html.unescape(value) for value in sweep_line[0].x] == [
        result.rows[0][sweep_axis], result.rows[1][sweep_axis]]


def test_object_sweep_preserves_other_conditions():
    rows = [row("a", "exact", n="2", **{
        "sweep_users.count": '{"mode":"fixed","n":2}',
        "sweep_candidates.placement": '{"mode":"random","count":3,"margin_m":1}'}),
        row("b", "exact", n="10", **{
            "sweep_users.count": '{"mode":"fixed","n":10}',
            "sweep_candidates.placement": '{"mode":"random","count":3,"margin_m":2}'})]
    fig = results_figure(analyze_results(rows, ["exact"]), x="n", metric="cost")
    assert {t.xaxis for t in fig.data} == {"x", "x2"}
    rows[1]["sweep_candidates.placement"] = rows[0]["sweep_candidates.placement"]
    rows[1]["sweep_users.count"] = '{"mode":"density","density_per_100m2":1}'
    fig = results_figure(analyze_results(rows, ["exact"]), x="n", metric="cost")
    assert {t.xaxis for t in fig.data} == {"x", "x2"}


def test_grid_spacing_and_shape_remain_distinct_conditions():
    rows = [row("a", "exact", m="4", **{
        "sweep_candidates.placement": '{"mode":"grid","spacing_m":10}'}),
        row("b", "exact", m="6", **{
            "sweep_candidates.placement": '{"mode":"grid","rows":2,"cols":3}'})]
    fig = results_figure(analyze_results(rows, ["exact"]), x="m", metric="cost")
    assert {t.xaxis for t in fig.data} == {"x", "x2"}


@pytest.mark.parametrize("objects", [True, False])
def test_equal_candidate_counts_do_not_merge_distinct_grid_shapes(objects):
    shapes = [(2, 3), (3, 2)]
    rows = []
    for index, (grid_rows, cols) in enumerate(shapes):
        sweep = ({"sweep_candidates.placement": json.dumps(
            {"mode": "grid", "rows": grid_rows, "cols": cols})} if objects else {
                "sweep_candidates.placement.rows": str(grid_rows),
                "sweep_candidates.placement.cols": str(cols)})
        rows.append(row(str(index), "exact", m="6", **sweep))
    fig = results_figure(analyze_results(rows, ["exact"]), x="m", metric="cost")
    assert {t.xaxis for t in fig.data} == {"x", "x2"}


def test_text_axis_natural_numeric_order():
    rows = [row(str(size), "exact", sweep_area=f"{size}x30") for size in (100, 9, 20)]
    fig = results_figure(analyze_results(rows, ["exact"]), x="sweep_area", metric="cost")
    assert list(traces(fig, "scatter")[0].x) == ["9x30", "20x30", "100x30"]
    assert list(fig.layout.xaxis.categoryarray) == ["9x30", "20x30", "100x30"]
