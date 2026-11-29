"""Скрипт для проведения серии имитационных экспериментов.
Выполняет N_RUNS прогонов для каждой стратегии снабжения, рассчитывает
выборочные средние и 95% доверительные интервалы, выводит сводные данные
и сохраняет результаты в каталог results/.
"""
import csv
import math
import os
import statistics
import time

import config as C
from model import run_simulation

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")

# критические значения t-распределения Стьюдента 95 %, двусторонний для df = 1..30
T_CRIT = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
          2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
          2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042]


def summarize(stations, depot):
    """Собирает показатели одного прогона по группам АЗС и ААЗС"""
    res = {}
    for kind in ("АЗС", "ААЗС"):
        group = [s for s in stations if s.kind == kind]
        total = sum(s.total for s in group)
        served = sum(s.served for s in group)
        res[kind] = {
            "total": total,
            "served": served,
            "share": served / total if total else 0.0,
            "lost_nofuel": sum(s.lost_nofuel for s in group),
            "lost_queue": sum(s.lost_queue for s in group),
            "lost_litres_queue": sum(s.lost_litres_queue for s in group),
            "lost_litres_nofuel": sum(s.lost_litres_nofuel for s in group),
            "capped_litres": sum(s.capped_litres for s in group),
            "unfinished": total - served - sum(s.lost_queue + s.lost_nofuel for s in group),
            "revenue": sum(s.revenue for s in group),
            "litres": sum(sum(s.litres_sold.values()) for s in group),
        }
    res["trips"] = depot.trips_by_day               # рейсы по дням
    res["trips_total"] = sum(d[2] + d[3] for d in depot.trips_by_day)
    res["mini_visits"] = [
        sum(s.visits_by_day[day] for s in stations if s.kind == "ААЗС") / C.N_MINI
        for day in range(C.SIM_DAYS)
    ]
    res["stations"] = stations
    return res


def mean(values):
    return statistics.fmean(values)


def ci(values):
    """Полуширина 95% доверительного интервала среднего"""
    values = list(values)
    n = len(values)
    if n < 2:
        return 0.0
    t = T_CRIT[n - 2] if n - 1 <= len(T_CRIT) else 1.96
    return t * statistics.stdev(values) / math.sqrt(n)


def group_stat(runs, kind, key):
    vals = [r[kind][key] for r in runs]
    return mean(vals), ci(vals)


def main():
    os.makedirs(OUT, exist_ok=True)
    all_results = {}
    for scenario, mode in C.SCENARIOS.items():
        for strategy, title in C.STRATEGIES.items():
            runs = []
            for r in range(C.N_RUNS):
                t0 = time.time()
                stations, depot = run_simulation(strategy, C.BASE_SEED + r, scenario)
                runs.append(summarize(stations, depot))
                print(f"[{mode}, {title}] прогон {r + 1}/{C.N_RUNS}, {time.time() - t0:.1f} с")
            all_results[mode, title] = runs

    write_summary(all_results)
    write_trips(all_results)
    write_stations(all_results)
    print(f"CSV сохранены в {OUT}")
    return all_results


def write_summary(all_results):
    with open(os.path.join(OUT, "summary.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["сценарий", "стратегия", "группа", "клиентов", "обслужено", "доля_обслуженных",
                    "доля_ДИ95", "потеряно_нет_топлива", "потеряно_очередь", "не_завершено",
                    "потери_очередь_л", "потери_нет_топлива_л", "ограничено_лимитом_л",
                    "выручка_руб", "выручка_ДИ95_руб", "продано_литров"])
        for (mode, title), runs in all_results.items():
            for kind in ("АЗС", "ААЗС"):
                share, share_ci = group_stat(runs, kind, "share")
                revenue, revenue_ci = group_stat(runs, kind, "revenue")
                queue_litres = group_stat(runs, kind, "lost_litres_queue")[0]
                fuel_litres = group_stat(runs, kind, "lost_litres_nofuel")[0]
                counts = [round(group_stat(runs, kind, key)[0], 1)
                          for key in ("lost_nofuel", "lost_queue", "unfinished")]
                w.writerow([mode, title, kind, round(group_stat(runs, kind, "total")[0], 1),
                            round(group_stat(runs, kind, "served")[0], 1),
                            round(share, 6), round(share_ci, 6), *counts,
                            round(queue_litres, 1), round(fuel_litres, 1),
                            round(group_stat(runs, kind, "capped_litres")[0], 1),
                            round(revenue), round(revenue_ci), round(group_stat(runs, kind, "litres")[0])])
                print(f"{mode}, {title}, {kind}  {share:.1%} обслужено, "
                      f"{revenue / 1e6:.1f} млн руб., потери {queue_litres:.0f} л из-за очереди "
                      f"и {fuel_litres:.0f} л из-за отсутствия топлива")


def write_trips(all_results):
    with open(os.path.join(OUT, "trips_by_day.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["сценарий", "стратегия", "день", "рейсов_2_секц", "рейсов_3_секц", "всего",
                    "визитов_на_одну_ААЗС"])
        for (mode, title), runs in all_results.items():
            for d in range(C.SIM_DAYS):
                t2 = mean(r["trips"][d][2] for r in runs)
                t3 = mean(r["trips"][d][3] for r in runs)
                visits = mean(r["mini_visits"][d] for r in runs)
                w.writerow([mode, title, d + 1, round(t2, 1), round(t3, 1), round(t2 + t3, 1),
                            round(visits, 2)])


def write_stations(all_results):
    with open(os.path.join(OUT, "stations.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["сценарий", "стратегия", "станция", "клиентов", "обслужено", "доля", "выручка_руб",
                    "потеряно_очередь", "потеряно_нет_топлива", "потери_очередь_л",
                    "потери_нет_топлива_л", "ограничено_лимитом_л", "визитов_бензовоза"])
        for (mode, title), runs in all_results.items():
            for s in runs[0]["stations"]:
                share = s.served / s.total if s.total else 0
                w.writerow([mode, title, s.name, s.total, s.served, round(share, 6), round(s.revenue),
                            s.lost_queue, s.lost_nofuel, round(s.lost_litres_queue, 1),
                            round(s.lost_litres_nofuel, 1), round(s.capped_litres, 1),
                            sum(s.visits_by_day)])


if __name__ == "__main__":
    main()
