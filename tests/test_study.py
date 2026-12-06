import csv
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import study


class StudyExportTests(unittest.TestCase):
    def test_csv_and_json_describe_the_same_scenario_and_solution(self):
        users = {
            "user-001": {"x_m": 1, "y_m": 0, "demand_mbps": 3},
            "user-002": {"x_m": 3, "y_m": 0, "demand_mbps": 9},
        }
        selected = {
            "id": "roof-01", "name": "Dach", "osm": "way/123",
            "x_m": 2, "y_m": 1, "radius_m": 5, "capacity_mbps": 15, "cost": 4,
        }
        candidates = {"roof-01": selected, "roof-02": {**selected, "id": "roof-02"}}
        assignment = dict.fromkeys(users, "roof-01")
        results = [
            {"method": "exact", "status": "skipped", "assignment": None,
             "cost": None, "active_points": None, "time_ms": None},
            {"method": "greedy", "status": "no_solution", "assignment": None,
             "cost": None, "active_points": None, "time_ms": 1},
            {"method": "hybrid", "status": "timeout", "assignment": assignment,
             "cost": 4, "active_points": 1, "time_ms": 1000},
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.multiple(study, ROOT=root, LOCATIONS=("pwr",), SIZES=("medium",),
                               SEEDS=(19,), DISTRIBUTIONS=("clustered",)),
                patch.object(study, "load_location", return_value={}),
                patch.object(study, "create_instance", return_value=(users, candidates)),
                patch.object(study, "compare_algorithms", return_value=results) as compare,
                patch("builtins.print"),
            ):
                study.main()

            compare.assert_called_once_with(users, candidates, include_exact=False)
            with (root / "results" / "study.csv").open(newline="", encoding="utf-8") as file:
                csv_rows = list(csv.DictReader(file))
            details = json.loads((root / "results" / "study_details.json").read_text(encoding="utf-8"))

        self.assertEqual(len(csv_rows), 3)
        scenario, = details
        self.assertEqual(scenario["users"], users)
        self.assertEqual(len(scenario["results"]), len(csv_rows))
        for row, result in zip(csv_rows, scenario["results"]):
            for key in ("location", "size", "distribution", "seed"):
                self.assertEqual(row[key], str(scenario[key]))
            self.assertEqual(row["method"], result["method"])
            self.assertEqual(row["status"], result["status"])
            self.assertEqual(row["users"], "2")
            self.assertEqual(row["candidates"], "2")
            self.assertEqual(row["cost_above_optimum"], "")

        for result in scenario["results"][:2]:
            self.assertIsNone(result["assignment"])
            self.assertEqual(result["active_access_points"], [])

        hybrid = scenario["results"][2]
        self.assertEqual(hybrid["assignment"], assignment)
        self.assertEqual(hybrid["active_access_points"], [selected])
        self.assertEqual(csv_rows[2]["cost"], str(hybrid["cost"]))
        self.assertEqual(csv_rows[2]["active_points"], str(hybrid["active_points"]))
        self.assertEqual(csv_rows[2]["time_ms"], str(hybrid["time_ms"]))
