import csv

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


def study_rows():
    for location_id in LOCATIONS:
        location = load_location(location_id)
        for size in SIZES:
            for seed in SEEDS:
                for distribution in DISTRIBUTIONS:
                    users, access_points = create_instance(location, size, distribution, seed)
                    results = compare_algorithms(users, access_points, include_exact=(size == "small"))
                    exact_result = results[0]
                    optimum = exact_result["cost"] if exact_result["status"] == "optimal" else None
                    for result in results:
                        difference = None
                        cost = result["cost"]
                        if cost is not None and optimum is not None:
                            difference = cost - optimum
                        yield {
                            "location": location_id,
                            "size": size,
                            "distribution": distribution,
                            "seed": seed,
                            "users": len(users),
                            "candidates": len(access_points),
                            "method": result["method"],
                            "status": result["status"],
                            "cost": cost,
                            "active_points": result["active_points"],
                            "time_ms": result["time_ms"],
                            "cost_above_optimum": difference,
                        }


def main():
    rows = list(study_rows())
    path = ROOT / "results" / "study.csv"
    path.parent.mkdir(exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Zapisano {len(rows)} wyników: {path}")


if __name__ == "__main__":
    main()
