import argparse
import json
import math
import random
import time
from pathlib import Path

from algorithms import (
    find_coverage,
    solution_cost,
    solve_exact,
    solve_greedy,
    solve_hybrid,
    validate_assignment,
)


ROOT = Path(__file__).resolve().parent
LOCATIONS = ("pwr", "nadodrze")
SIZES = ("small", "medium", "large")
DISTRIBUTIONS = ("uniform", "clustered")
SEEDS = (7, 19, 43)
TIME_LIMIT_SECONDS = 1.0
METHODS = (
    ("exact", solve_exact),
    ("greedy", solve_greedy),
    ("hybrid", solve_hybrid),
)


def load_location(location_id):
    with (ROOT / "data" / f"{location_id}.json").open(encoding="utf-8") as file:
        return json.load(file)


def create_instance(location, size, distribution, seed):
    if distribution not in DISTRIBUTIONS:
        raise ValueError(f"Unknown distribution: {distribution}")

    scenario = location["sizes"][size]
    west, south, east, north = scenario["bounds_m"]
    access_points = {
        point["id"]: point for point in location["candidates"][:scenario["candidate_count"]]
    }

    position_random = random.Random(seed)
    demand_random = random.Random(f"demand-{seed}")

    def uniform_position():
        return position_random.uniform(west, east), position_random.uniform(south, north)

    centers = []
    short_side_m = min(east - west, north - south)
    spread_m = short_side_m / 12
    if distribution == "clustered":
        while len(centers) < 3:
            center = uniform_position()
            if all(math.dist(center, other) >= short_side_m / 3 for other in centers):
                centers.append(center)

    users = {}
    for index in range(scenario["users"]):
        if distribution == "uniform":
            x_m, y_m = uniform_position()
        else:
            center_x, center_y = centers[index % len(centers)]
            while True:
                x_m = position_random.gauss(center_x, spread_m)
                y_m = position_random.gauss(center_y, spread_m)
                if west <= x_m <= east and south <= y_m <= north:
                    break
        users[f"user-{index + 1:03}"] = {
            "x_m": x_m,
            "y_m": y_m,
            "demand_mbps": demand_random.randint(3, 9),
        }
    return users, access_points


def compare_algorithms(users, access_points, include_exact):
    coverage = find_coverage(users, access_points)
    results = []
    for method, solve in METHODS:
        if method == "exact" and not include_exact:
            results.append({
                "method": method, "status": "skipped", "assignment": None,
                "cost": None, "active_points": None, "time_ms": None,
            })
            continue

        start = time.perf_counter()
        status, assignment = solve(users, access_points, coverage, start + TIME_LIMIT_SECONDS)
        time_ms = (time.perf_counter() - start) * 1000
        cost = None
        active_points = None
        if assignment is not None:
            if not validate_assignment(assignment, users, access_points):
                raise RuntimeError(f"{method}: niepoprawne przypisanie użytkowników")
            cost = solution_cost(assignment, access_points)
            active_points = len(set(assignment.values()))
        results.append({
            "method": method, "status": status, "assignment": assignment,
            "cost": cost, "active_points": active_points, "time_ms": time_ms,
        })
    return results


def plot_map(location, size, distribution, users, access_points, result, path):
    from matplotlib import pyplot as plt
    from matplotlib.patches import Circle, PathPatch
    from matplotlib.path import Path as PlotPath

    figure, axes = plt.subplots(figsize=(8, 8), layout="constrained")
    for street in location["streets"]:
        x_values, y_values = zip(*street["points"])
        axes.plot(x_values, y_values, color="0.62", linewidth=1.1, zorder=1)

    for building in location["buildings"]:
        for polygon in building["polygons"]:
            rings = [PlotPath(ring, closed=True) for ring in polygon]
            outline = PlotPath.make_compound_path(*rings)
            axes.add_patch(PathPatch(outline, facecolor="0.91", edgecolor="0.72", linewidth=0.5))

    assignment = result["assignment"] if result is not None else {}
    selected_points = set(assignment.values())
    for point_id in sorted(selected_points):
        point = access_points[point_id]
        center = point["x_m"], point["y_m"]
        axes.add_patch(Circle(center, point["radius_m"], facecolor="tab:blue",
                              edgecolor="tab:blue", alpha=0.08, zorder=2))
    for user_id, point_id in assignment.items():
        user = users[user_id]
        point = access_points[point_id]
        axes.plot([user["x_m"], point["x_m"]], [user["y_m"], point["y_m"]],
                  color="tab:blue", linewidth=0.6, alpha=0.35, zorder=3)

    axes.scatter([user["x_m"] for user in users.values()],
                 [user["y_m"] for user in users.values()],
                 s=16, color="tab:orange", label="Użytkownicy", zorder=4)
    unselected = [point for point_id, point in access_points.items()
                  if point_id not in selected_points]
    axes.scatter([point["x_m"] for point in unselected], [point["y_m"] for point in unselected],
                 marker="^", color="0.45", label="Pozostałe dachy", zorder=5)
    if selected_points:
        active = [access_points[point_id] for point_id in sorted(selected_points)]
        axes.scatter([point["x_m"] for point in active], [point["y_m"] for point in active],
                     marker="^", s=65, color="tab:blue", label="Wybrane AP", zorder=6)

    west, south, east, north = location["sizes"][size]["bounds_m"]
    axes.set(xlim=(west, east), ylim=(south, north), xlabel="x [m]", ylabel="y [m]")
    axes.set_aspect("equal")
    size_label = {"small": "Mały", "medium": "Średni", "large": "Duży"}[size]
    distribution_label = "równomierny" if distribution == "uniform" else "skupiskowy"
    axes.set_title(
        f'{location["name"]}\n{size_label}, rozkład {distribution_label}: '
        f'{len(users)} użytkowników, {len(access_points)} dachów'
    )
    axes.legend(loc="upper center", bbox_to_anchor=(0.5, 0), ncols=3, borderaxespad=3.5)
    if result is None:
        description = "Brak poprawnego rozwiązania"
    else:
        description = f'{result["method"]}: {result["active_points"]} AP, koszt {result["cost"]}'
        if result["status"] == "timeout":
            description += " (limit czasu)"
    figure.supxlabel(f'{description}  |  Geometria: {location["source"]["attribution"]}, ODbL')
    figure.savefig(path, dpi=150)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description="Porównanie algorytmów rozmieszczenia AP.")
    parser.add_argument("location", choices=LOCATIONS)
    parser.add_argument("--size", choices=SIZES, help="skala (domyślnie: small, z --plot: large)")
    parser.add_argument("--distribution", choices=DISTRIBUTIONS, default="uniform")
    parser.add_argument("--plot", action="store_true", help="zapisz mapę wyniku (wymaga Matplotlib)")
    args = parser.parse_args()

    location = load_location(args.location)
    size = args.size or ("large" if args.plot else "small")
    users, access_points = create_instance(location, size, args.distribution, SEEDS[0])
    results = compare_algorithms(users, access_points, include_exact=(size == "small"))
    print(f'{location["name"]} ({size}, {args.distribution}): '
          f'{len(users)} użytkowników, {len(access_points)} dachów')
    best_result = None
    for result in results:
        summary = f'{result["method"]}: {result["status"]}'
        if result["time_ms"] is not None:
            summary += f', {result["time_ms"]:.2f} ms'
        if result["cost"] is not None:
            summary += f', koszt {result["cost"]}, AP: {result["active_points"]}'
            if best_result is None or result["cost"] < best_result["cost"]:
                best_result = result
        print(summary)

    if args.plot:
        file_name = f"{args.location}.png"
        if size != "large" or args.distribution != "uniform":
            file_name = f"{args.location}-{size}-{args.distribution}.png"
        path = ROOT / "results" / file_name
        path.parent.mkdir(exist_ok=True)
        try:
            plot_map(location, size, args.distribution, users, access_points, best_result, path)
        except ModuleNotFoundError as error:
            if error.name != "matplotlib":
                raise
            parser.exit(1, "Opcja --plot wymaga Matplotlib: python -m pip install matplotlib\n")
        print(f"Mapa: {path}")


if __name__ == "__main__":
    main()
