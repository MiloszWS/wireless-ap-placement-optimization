import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from run import (
    DISTRIBUTIONS,
    LOCATIONS,
    ROOT,
    SEEDS,
    SIZES,
    compare_algorithms,
    create_instance,
    load_location,
)


def study_scenarios():
    for location_id in LOCATIONS:
        location = load_location(location_id)
        for size in SIZES:
            for seed in SEEDS:
                for distribution in DISTRIBUTIONS:
                    users, access_points = create_instance(location, size, distribution, seed)
                    results = compare_algorithms(users, access_points, include_exact=(size == "small"))
                    scenario = {
                        "location": location_id,
                        "size": size,
                        "distribution": distribution,
                        "seed": seed,
                    }
                    yield scenario, users, access_points, results


def study_rows(scenarios=None):
    if scenarios is None:
        scenarios = study_scenarios()

    for scenario, users, access_points, results in scenarios:
        exact_result = results[0]
        optimum = exact_result["cost"] if exact_result["status"] == "optimal" else None
        for result in results:
            cost = result["cost"]
            yield {
                **scenario,
                "users": len(users),
                "candidates": len(access_points),
                "method": result["method"],
                "status": result["status"],
                "cost": cost,
                "active_points": result["active_points"],
                "time_ms": result["time_ms"],
                "cost_above_optimum": cost - optimum if cost is not None and optimum is not None else None,
            }


def scenario_details(scenario, users, access_points, results):
    detailed_results = []
    for result in results:
        assignment = result["assignment"]
        active_ids = sorted(set(assignment.values())) if assignment is not None else []
        detailed_results.append({
            **result,
            "active_access_points": [access_points[point_id] for point_id in active_ids],
        })
    return {**scenario, "users": users, "results": detailed_results}


def main():
    scenarios = list(study_scenarios())
    rows = list(study_rows(scenarios))
    details = [scenario_details(*scenario) for scenario in scenarios]

    directory = ROOT / "results"
    directory.mkdir(exist_ok=True)
    csv_path = directory / "study.csv"
    details_path = directory / "study_details.json"
    with TemporaryDirectory(dir=directory) as staging:
        staged_csv = Path(staging) / csv_path.name
        staged_details = Path(staging) / details_path.name
        with staged_csv.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        with staged_details.open("w", encoding="utf-8") as file:
            json.dump(details, file, ensure_ascii=False, indent=2)
            file.write("\n")
        staged_csv.replace(csv_path)
        staged_details.replace(details_path)
    print(f"Zapisano {len(rows)} wyników: {csv_path}")
    print(f"Zapisano szczegóły {len(details)} scenariuszy: {details_path}")


if __name__ == "__main__":
    main()
