import heapq
import math
import time
from itertools import combinations


def in_range(user, access_point):
    distance_m = math.hypot(
        user["x_m"] - access_point["x_m"], user["y_m"] - access_point["y_m"]
    )
    return distance_m <= access_point["radius_m"]


def find_coverage(users, access_points):
    coverage = {}
    for user_id, user in users.items():
        coverage[user_id] = set()
        for point_id, access_point in access_points.items():
            if in_range(user, access_point):
                coverage[user_id].add(point_id)
    return coverage


def solution_cost(assignment, access_points):
    return sum(access_points[point_id]["cost"] for point_id in set(assignment.values()))


def validate_assignment(assignment, users, access_points):
    if assignment is None or assignment.keys() != users.keys():
        return False

    assigned_demand = {}
    for user_id, point_id in assignment.items():
        user = users[user_id]
        access_point = access_points.get(point_id)
        if access_point is None or not in_range(user, access_point):
            return False
        assigned_demand[point_id] = assigned_demand.get(point_id, 0) + user["demand_mbps"]
        if assigned_demand[point_id] > access_point["capacity_mbps"]:
            return False
    return True


def check_time(deadline):
    if time.perf_counter() >= deadline:
        raise TimeoutError


def assign_users(users, access_points, coverage, selected_points, deadline):
    check_time(deadline)
    remaining_capacity = {
        point_id: access_points[point_id]["capacity_mbps"] for point_id in selected_points
    }
    if sum(remaining_capacity.values()) < sum(user["demand_mbps"] for user in users.values()):
        return None

    options = {}
    demand_by_options = {}
    for user_id, user in users.items():
        available = tuple(
            point_id for point_id in sorted(coverage[user_id] & selected_points)
            if remaining_capacity[point_id] >= user["demand_mbps"]
        )
        if not available:
            return None
        options[user_id] = available
        demand_by_options[available] = demand_by_options.get(available, 0) + user["demand_mbps"]

    for available, demand in demand_by_options.items():
        if demand > sum(remaining_capacity[point_id] for point_id in available):
            return None

    def priority(user_id):
        return len(options[user_id]), -users[user_id]["demand_mbps"], user_id

    ordered_users = sorted(users, key=priority)
    assignment = {}

    def search(user_index):
        check_time(deadline)
        if user_index == len(ordered_users):
            return True

        user_id = ordered_users[user_index]
        demand = users[user_id]["demand_mbps"]
        for point_id in options[user_id]:
            if remaining_capacity[point_id] < demand:
                continue
            remaining_capacity[point_id] -= demand
            assignment[user_id] = point_id
            if search(user_index + 1):
                return True
            remaining_capacity[point_id] += demand
            del assignment[user_id]
        return False

    if search(0):
        return assignment
    return None


def solve_exact(users, access_points, coverage, deadline):
    point_ids = sorted(access_points)
    pending_subsets = [(0, ())]
    try:
        while pending_subsets:
            check_time(deadline)
            cost, indices = heapq.heappop(pending_subsets)
            selected_points = {point_ids[index] for index in indices}
            assignment = assign_users(users, access_points, coverage, selected_points, deadline)
            # Costs are positive, so no child can be cheaper than its parent.
            if assignment is not None:
                return "optimal", assignment

            next_index = indices[-1] + 1 if indices else 0
            for index in range(next_index, len(point_ids)):
                new_cost = cost + access_points[point_ids[index]]["cost"]
                heapq.heappush(pending_subsets, (new_cost, (*indices, index)))
    except TimeoutError:
        return "timeout", None
    return "infeasible", None


def greedy_assignment(users, access_points, coverage, deadline):
    unassigned_users = set(users)
    available_points = set(access_points)
    assignment = {}

    try:
        while unassigned_users and available_points:
            check_time(deadline)

            def priority(user_id):
                alternatives = len(coverage[user_id] & available_points)
                return alternatives, -users[user_id]["demand_mbps"], user_id

            ordered_users = sorted(unassigned_users, key=priority)
            best_point = None
            best_users = []
            best_score = (0, 0)
            for point_id in sorted(available_points):
                check_time(deadline)
                access_point = access_points[point_id]
                remaining_capacity = access_point["capacity_mbps"]
                served_users = []
                for user_id in ordered_users:
                    demand = users[user_id]["demand_mbps"]
                    if point_id in coverage[user_id] and demand <= remaining_capacity:
                        served_users.append(user_id)
                        remaining_capacity -= demand

                served_demand = access_point["capacity_mbps"] - remaining_capacity
                score = (len(served_users) / access_point["cost"], served_demand)
                if score > best_score:
                    best_point = point_id
                    best_users = served_users
                    best_score = score

            if best_point is None:
                break
            for user_id in best_users:
                assignment[user_id] = best_point
                unassigned_users.remove(user_id)
            available_points.remove(best_point)
    except TimeoutError:
        return "timeout", assignment

    if unassigned_users:
        return "no_solution", assignment
    return "feasible", assignment


def solve_greedy(users, access_points, coverage, deadline):
    status, assignment = greedy_assignment(users, access_points, coverage, deadline)
    return status, assignment if len(assignment) == len(users) else None


def repair_assignment(partial, users, access_points, coverage, deadline):
    selected_points = set(partial.values())
    remaining_points = sorted(
        access_points.keys() - selected_points,
        key=lambda point_id: (access_points[point_id]["cost"], point_id),
    )
    assignment = assign_users(users, access_points, coverage, selected_points, deadline)
    for point_id in remaining_points:
        if assignment is not None:
            break
        selected_points.add(point_id)
        assignment = assign_users(users, access_points, coverage, selected_points, deadline)
    return assignment


def improve_assignment(assignment, users, access_points, coverage, deadline):
    selected_points = set(assignment.values())
    ordered_points = sorted(
        selected_points, key=lambda point_id: (-access_points[point_id]["cost"], point_id)
    )
    for point_id in ordered_points:
        replacement = assign_users(
            users, access_points, coverage, selected_points - {point_id}, deadline
        )
        if replacement is not None:
            return replacement

    unused_points = sorted(
        access_points.keys() - selected_points,
        key=lambda point_id: (access_points[point_id]["cost"], point_id),
    )
    for first, second in combinations(ordered_points, 2):
        removed_cost = access_points[first]["cost"] + access_points[second]["cost"]
        for point_id in unused_points:
            check_time(deadline)
            if access_points[point_id]["cost"] >= removed_cost:
                break
            new_selection = (selected_points - {first, second}) | {point_id}
            replacement = assign_users(users, access_points, coverage, new_selection, deadline)
            if replacement is not None:
                return replacement
    return None


def solve_hybrid(users, access_points, coverage, deadline):
    status, partial = greedy_assignment(users, access_points, coverage, deadline)
    assignment = partial if len(partial) == len(users) else None
    if status == "timeout":
        return status, assignment

    try:
        if assignment is None:
            assignment = repair_assignment(partial, users, access_points, coverage, deadline)
        if assignment is None:
            return "no_solution", None

        while True:
            check_time(deadline)
            improved = improve_assignment(assignment, users, access_points, coverage, deadline)
            if improved is None:
                return "feasible", assignment
            assignment = improved
    except TimeoutError:
        return "timeout", assignment
