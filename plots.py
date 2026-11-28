"""Построение графиков результатов моделирования для отчета"""
import csv
import os

import config as C
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")


def read(name):
    with open(os.path.join(OUT, name), encoding="utf-8-sig") as f:
        return list(csv.DictReader(f, delimiter=";"))


def plot_trips(scenario, suffix):
    """Рейсы бензовозов по дням"""
    rows = [r for r in read("trips_by_day.csv") if r["сценарий"] == scenario]
    strategies = sorted({r["стратегия"] for r in rows})
    fig, axes = plt.subplots(1, len(strategies), figsize=(12, 4.5), sharey=True)
    for ax, strat in zip(axes, strategies):
        data = [r for r in rows if r["стратегия"] == strat]
        days = [int(r["день"]) for r in data]
        t2 = [float(r["рейсов_2_секц"]) for r in data]
        t3 = [float(r["рейсов_3_секц"]) for r in data]
        ax.bar(days, t2, label="2-секционные")
        ax.bar(days, t3, bottom=t2, label="3-секционные")
        ax.set_title(f"Стратегия {strat}")
        ax.set_xlabel("день")
        ax.set_xticks(days)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        ax.set_axisbelow(True)
    axes[0].set_ylabel("число рейсов")
    axes[0].legend()
    fig.suptitle(scenario)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, f"trips_by_day{suffix}.png"), dpi=150)
    plt.close(fig)


def plot_share_and_revenue(scenario, suffix):
    """Доля обслуженных клиентов и выручка по группам станций"""
    rows = [r for r in read("summary.csv") if r["сценарий"] == scenario]
    groups = ["АЗС", "ААЗС"]
    strategies = sorted({r["стратегия"] for r in rows})
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.5))
    width = 0.35
    for i, strat in enumerate(strategies):
        sel = {r["группа"]: r for r in rows if r["стратегия"] == strat}
        x = [g + i * width for g in range(len(groups))]
        share_vals = [float(sel[g]["доля_обслуженных"]) * 100 for g in groups]
        rev_vals = [float(sel[g]["выручка_руб"]) / 1e6 for g in groups]
        b1 = a1.bar(x, share_vals, width, label=strat)
        b2 = a2.bar(x, rev_vals, width, label=strat)
        a1.bar_label(b1, fmt="%.1f%%", padding=3, fontsize=9)
        a2.bar_label(b2, fmt="%.1f", padding=3, fontsize=9)

    max_rev = max(float(r["выручка_руб"]) / 1e6 for r in rows)
    a1.set_ylim(0, 115)
    a2.set_ylim(0, max_rev * 1.15)

    for ax, title, yl in ((a1, "Доля обслуженных клиентов", "%"),
                          (a2, f"Выручка за {C.SIM_DAYS} суток", "млн руб")):
        ax.set_xticks([g + width / 2 for g in range(len(groups))])
        ax.set_xticklabels(groups)
        ax.set_title(title)
        ax.set_ylabel(yl)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        ax.set_axisbelow(True)

    a1.legend()
    fig.suptitle(scenario)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, f"share_and_revenue{suffix}.png"), dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    for key, scenario in C.SCENARIOS.items():
        suffix = "" if key == "normal" else f"_{key}"
        plot_trips(scenario, suffix)
        plot_share_and_revenue(scenario, suffix)
    print("Графики сохранены в", OUT)
