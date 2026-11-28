"""Модульные тесты корректности имитационной модели"""
from unittest.mock import patch

import simpy

import config as C
import model
from model import Depot, Station


def make_station(strategy="level"):
    env = simpy.Environment()
    depot = Depot(env)
    st = Station(env, depot, "АЗС-тест", "АЗС", C.AZS_CAP, C.CHANNELS_AZS, strategy)
    return st, depot


def test_order_refill_whole_sections_and_no_overflow():
    """Заказываются только целые секции, и бак не переполнится"""
    st, depot = make_station()
    st.level["92"] = 5000                       # бак 92 на 30000 л, свободно 25000
    st.order_refill("92")
    assert st.pending["92"] == 4                # 4 секции = 24000 л
    assert st.level["92"] + st.pending["92"] * C.SECTION_VOLUME <= st.cap["92"]
    # повторный заказ при уже заказанном ничего не добавляет
    st.order_refill("92")
    assert st.pending["92"] == 4


def test_order_refill_full_tank_orders_nothing():
    st, depot = make_station()
    st.order_refill("92")                       # бак полный
    assert st.pending["92"] == 0 and not depot.orders


def test_critical_level_threshold():
    """Заказ делается только при запасе <= 25 % емкости, и только один раз."""
    st, depot = make_station("level")
    st.level["95"] = 0.30 * st.cap["95"]        # выше порога - заказа нет
    st.check_critical_level("95")
    assert st.pending["95"] == 0
    st.level["95"] = 0.25 * st.cap["95"]        # на пороге - заказ
    st.check_critical_level("95")
    assert st.pending["95"] > 0
    first = st.pending["95"]
    st.check_critical_level("95")               # повторная проверка - без дубля
    assert st.pending["95"] == first


def test_time_strategy_ignores_level_check():
    st, depot = make_station("time")
    st.level["95"] = 0
    st.check_critical_level("95")
    assert st.pending["95"] == 0                # при стратегии "по времени" не срабатывает


def test_fuel_balance_and_levels_after_run():
    """Баланс топлива: начальный запас + приход - расход = остаток (для обеих стратегий)."""
    old_days = C.SIM_DAYS
    C.SIM_DAYS = 1                              # для скорости проверяем одни сутки
    try:
        for strategy in C.STRATEGIES:
            stations, depot = model.run_simulation(strategy, seed=1)
            for st in stations:
                for fuel, cap in st.cap.items():
                    assert -1e-6 <= st.level[fuel] <= cap + 1e-6
                    initial = cap * C.INITIAL_LEVEL_SHARE
                    diff = initial + st.litres_received[fuel] - st.level[fuel] - st.litres_sold[fuel]
                    # расхождение - только заправки, не завершенные к концу суток
                    assert -1e-6 <= diff <= C.TRUCK_VOLUME[1] * C.CHANNELS_AZS
    finally:
        C.SIM_DAYS = old_days


def test_same_clients_for_both_strategies():
    """Клиентский поток не зависит от стратегии"""
    old_days = C.SIM_DAYS
    C.SIM_DAYS = 1
    try:
        totals = []
        for scenario in C.SCENARIOS:
            for strategy in C.STRATEGIES:
                stations, _ = model.run_simulation(strategy, seed=7, scenario=scenario)
                totals.append([s.total for s in stations])
        assert all(total == totals[0] for total in totals)
    finally:
        C.SIM_DAYS = old_days


def test_crisis_caps_gasoline_only():
    st, _ = make_station()
    st.env.process(model.client(st.env, st, "92", 75, "crisis"))
    st.env.process(model.client(st.env, st, "ДТ", 75, "crisis"))
    st.env.run(until=10)
    assert st.served == 2
    assert st.litres_sold["92"] == 40
    assert st.litres_sold["ДТ"] == 75
    assert st.capped_litres == 35


def test_queue_counts_litres_of_departing_clients():
    for scenario in C.SCENARIOS:
        st, _ = make_station()
        reservations = [st.channels.request() for _ in range(st.channels.capacity)]
        count = C.CRISIS_QUEUE_CAPACITY + 1 if scenario == "crisis" else 1
        for _ in range(count):
            st.env.process(model.client(st.env, st, "92", 75, scenario))
        st.env.run(until=C.MAX_WAIT + 1)
        assert st.lost_queue == 1
        assert st.lost_litres_queue == (40 if scenario == "crisis" else 75)
        for req in reservations:
            st.channels.release(req)


def test_truck_waits_for_loading_bay_and_preserves_orders():
    st, depot = make_station()
    st.level["92"] = 0
    st.order_refill("92")
    reservations = [depot.loading_bays.request() for _ in range(C.LOADING_BAYS)]
    latest_load = C.SHIFT - C.LOAD_TIME - C.UNLOAD_TIME - 2 * st.travel
    st.env.run(until=latest_load + 1)
    assert not depot.loading_bays.queue
    st.env.run(until=C.SHIFT)
    assert sum(depot.trips_by_day[0].values()) == 0
    assert len(depot.orders) == st.pending["92"] == 5

    for req in reservations:
        depot.loading_bays.release(req)
    st.env.run(until=C.SHIFT + C.LOAD_TIME + st.travel + C.UNLOAD_TIME + 1)
    assert sum(depot.trips_by_day[0].values()) > 0
    assert st.level["92"] == C.AZS_CAP["92"]
    assert st.pending["92"] == 0


def test_truck_trip_limit_resets_between_shifts():
    with patch.dict(C.FLEET, {2: 1}, clear=True):
        st, depot = make_station()
        for fuel in st.cap:
            st.level[fuel] = 0
            st.order_refill(fuel)

        # Четыре цикла по 110 минут помещаются в смену, но разрешены только три.
        st.env.run(until=C.SHIFT)
        assert depot.trips_by_day[0][2] == 3
        assert depot.sections_delivered == 6
        assert depot.orders

        st.env.run(until=C.SHIFT + 1)
        assert depot.trips_by_day[0][2] == 4


def test_mini_critical_refill_groups_fuels_in_one_visit():
    env = simpy.Environment()
    depot = Depot(env)
    st = Station(env, depot, "ААЗС-тест", "ААЗС", C.MINI_CAP, C.CHANNELS_MINI, "level")
    st.level.update({"92": 6000, "95": 6500})
    st.check_critical_level("92")
    assert not depot.orders

    st.level["92"] = 3800
    st.check_critical_level("92")
    st.check_critical_level("95")
    assert st.pending == {"92": 2, "95": 1}
    assert len(depot.orders) == 3
    assert not depot.take_load(capacity=2, remaining=C.SHIFT)

    env.run(until=C.LOAD_TIME + st.travel + C.UNLOAD_TIME + 1)
    assert st.visits_by_day[0] == 1
    assert depot.trips_by_day[0] == {2: 0, 3: 1}
    assert st.level == {"92": 15800, "95": 12500}
    assert st.pending == {"92": 0, "95": 0}


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("OK  ", t.__name__)
    print(f"\nВсе проверки пройдены: {len(tests)}")
