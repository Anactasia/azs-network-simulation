"""Имитационная модель сети АЗС на SimPy.
Описывает процессы генерации клиентов, обслуживания на станциях,
работы менеджеров и доставки топлива бензовозами с нефтебазы.
"""
import random
import simpy
import config as C


class Station:
    """Станция  с баками топлива и каналами обслуживания"""

    def __init__(self, env, depot, name, kind, capacity, channels, strategy, travel=25):
        self.env = env
        self.depot = depot
        self.name = name
        self.kind = kind                      # АЗС или ААЗС
        self.cap = dict(capacity)             # eмкость баков по видам топлива
        self.level = {f: c * C.INITIAL_LEVEL_SHARE for f, c in capacity.items()}
        self.pending = {f: 0 for f in capacity}   # заказано секций в пути
        self.travel = travel
        self.visits_by_day = [0] * C.SIM_DAYS
        self.strategy = strategy
        self.coordinated_refill = kind == "ААЗС" and strategy == "level"
        self.channels = simpy.Resource(env, capacity=channels)

        self.total = 0                        # всего прибывших клиентов
        self.served = 0                       # успешно обслужено
        self.lost_nofuel = 0                  # отказов из-за отсутствия топлива
        self.lost_queue = 0                   # отказов из-за переполнения очереди
        self.lost_litres_queue = 0.0
        self.lost_litres_nofuel = 0.0
        self.capped_litres = 0.0
        self.revenue = 0.0                    # суммарная выручка, руб
        self.litres_sold = {f: 0.0 for f in capacity}
        self.litres_received = {f: 0.0 for f in capacity}

    def order_refill(self, fuel, limit=None):
        """Возвращает число заказанных целых секций под свободный объем бака."""
        projected = self.level[fuel] + self.pending[fuel] * C.SECTION_VOLUME
        free = self.cap[fuel] - projected
        n_sections = int(free // C.SECTION_VOLUME)
        if limit is not None:
            n_sections = min(n_sections, limit)
        if n_sections > 0:
            self.pending[fuel] += n_sections
            self.depot.add_order(self, fuel, n_sections)
        return n_sections

    def check_critical_level(self, fuel):
        """Проверяет порог остатка топлива для стратегии по критическому уровню."""
        if self.strategy != "level":
            return
        if self.coordinated_refill:
            self.check_mini_refill()
            return

        projected = self.level[fuel] + self.pending[fuel] * C.SECTION_VOLUME
        if projected <= C.CRITICAL_SHARE * self.cap[fuel]:
            self.order_refill(fuel)

    def check_mini_refill(self):
        """Объединяет долив двух баков мини-АЗС в заявку на один визит."""
        if any(self.pending.values()):
            return
        fuels = sorted(self.cap, key=lambda fuel: self.level[fuel] / self.cap[fuel])
        if self.level[fuels[0]] > C.MINI_CRITICAL_SHARE * self.cap[fuels[0]]:
            return

        free_slots = max(C.FLEET)
        for fuel in fuels:
            free_slots -= self.order_refill(fuel, limit=free_slots)

    def receive(self, fuel, litres):
        self.level[fuel] += litres
        self.litres_received[fuel] += litres
        self.pending[fuel] -= 1
        assert self.level[fuel] <= self.cap[fuel] + 1e-6, "перелив бака"
        if self.coordinated_refill:
            self.check_mini_refill()


def client(env, st, fuel, requested, scenario="normal"):
    """Очередь и отказ учитываются по объему, разрешенному к отпуску."""
    st.total += 1
    crisis = scenario == "crisis"
    volume = min(requested, C.CRISIS_GASOLINE_LIMIT) if crisis and fuel != "ДТ" else requested
    st.capped_litres += requested - volume

    if not crisis and st.level[fuel] < volume:
        st.lost_nofuel += 1
        st.lost_litres_nofuel += volume
        return

    if crisis and len(st.channels.queue) >= C.CRISIS_QUEUE_CAPACITY:
        st.lost_queue += 1
        st.lost_litres_queue += volume
        return

    with st.channels.request() as req:
        if crisis:
            yield req
        else:
            result = yield req | env.timeout(C.MAX_WAIT)
            if req not in result:
                st.lost_queue += 1
                st.lost_litres_queue += volume
                return

        if st.level[fuel] < volume:
            st.lost_nofuel += 1
            st.lost_litres_nofuel += volume
            return

        st.level[fuel] -= volume
        st.check_critical_level(fuel)
        yield env.timeout(C.SERVICE_OVERHEAD + volume / C.FUELING_SPEED)

        st.served += 1
        st.revenue += volume * C.PRICE[fuel]
        st.litres_sold[fuel] += volume


def client_generator(env, rng, azs_list, mini_list, scenario):
    """Один независимый поток на каждую ТРК с маршрутизацией по типу топлива."""
    while True:
        yield env.timeout(rng.uniform(0, C.INTERVAL_MAX))

        fuel = rng.choice(C.FUELS)
        bounds = C.TRUCK_VOLUME if rng.random() < C.TRUCK_CLIENT_SHARE else C.CAR_VOLUME
        volume = rng.uniform(*bounds)
        if fuel in ("98", "ДТ") or rng.random() < C.SHARE_92_95_TO_AZS:
            group = azs_list
        else:
            group = mini_list
        st = rng.choice(group)
        env.process(client(env, st, fuel, volume, scenario))


def station_timer(env, rng, st):
    """Таймер периодического пополнения запасов для стратегии по времени"""
    yield env.timeout(rng.uniform(0, C.REFILL_PERIOD))   # случайный сдвиг начальной фазы
    while True:
        for fuel in st.cap:
            st.order_refill(fuel)
        yield env.timeout(C.REFILL_PERIOD)


class Depot:
    """Заявки на секции и конечный парк, работающий восьмичасовыми сменами."""

    def __init__(self, env):
        self.env = env
        self.orders = []
        self.loading_bays = simpy.Resource(env, capacity=C.LOADING_BAYS)
        self.trips_by_day = [{2: 0, 3: 0} for _ in range(C.SIM_DAYS)]
        self.sections_delivered = 0
        for capacity, count in C.FLEET.items():
            for _ in range(count):
                env.process(self.truck(capacity))

    def add_order(self, station, fuel, n_sections):
        self.orders.extend([(station, fuel)] * n_sections)

    @staticmethod
    def route_duration(route):
        stops = list(route)
        # Время между станциями учитывает разницу удаленности от нефтебазы.
        between = sum(10 + abs(a.travel - b.travel) for a, b in zip(stops, stops[1:]))
        return stops[0].travel + between + C.UNLOAD_TIME * len(stops) + stops[-1].travel

    def take_load(self, capacity, remaining):
        self.orders.sort(key=lambda s: s[0].level[s[1]] / s[0].cap[s[1]])
        by_station = {}
        for index, (station, fuel) in enumerate(self.orders):
            by_station.setdefault(station, []).append((index, fuel))

        selected = []
        route = {}
        for station, sections in by_station.items():
            free_slots = capacity - len(selected)
            if len(sections) > free_slots and (selected or station.coordinated_refill):
                continue
            load = sections[:free_slots]
            route[station] = [fuel for _, fuel in load]
            if C.LOAD_TIME + self.route_duration(route) > remaining:
                del route[station]
                continue
            selected.extend(index for index, _ in load)
            if len(selected) == capacity:
                break

        for index in sorted(selected, reverse=True):
            del self.orders[index]
        return route

    def truck(self, capacity):
        while True:
            shift_end = (int(self.env.now // C.SHIFT) + 1) * C.SHIFT
            trips = 0
            while self.env.now < shift_end and trips < C.MAX_TRIPS_PER_SHIFT:
                route = self.take_load(capacity, shift_end - self.env.now)
                if not route:
                    yield self.env.timeout(min(C.DISPATCH_WINDOW, shift_end - self.env.now))
                    continue

                latest_load = shift_end - C.LOAD_TIME - self.route_duration(route)
                with self.loading_bays.request() as bay:
                    result = yield bay | self.env.timeout(latest_load - self.env.now)
                    if bay in result:
                        day = int(self.env.now // C.DAY)
                        self.trips_by_day[day][capacity] += 1
                        trips += 1
                        yield self.env.timeout(C.LOAD_TIME)

                if bay not in result:
                    for station, fuels in route.items():
                        self.orders.extend((station, fuel) for fuel in fuels)
                    yield self.env.timeout(min(C.DISPATCH_WINDOW, shift_end - self.env.now))
                    continue

                yield from self.deliver(route)
                assert self.env.now <= shift_end

            if self.env.now < shift_end:
                yield self.env.timeout(shift_end - self.env.now)

    def deliver(self, route):
        previous = None
        for station, fuels in route.items():
            travel = station.travel if previous is None else 10 + abs(previous.travel - station.travel)
            yield self.env.timeout(travel + C.UNLOAD_TIME)
            for fuel in fuels:
                station.receive(fuel, C.SECTION_VOLUME)
                self.sections_delivered += 1
            day = int(self.env.now // C.DAY)
            station.visits_by_day[day] += 1
            previous = station
        yield self.env.timeout(previous.travel)


def run_simulation(strategy, seed, scenario="normal"):
    """Один прогон имитационной модели на SIM_DAYS суток"""
    # раздельные генераторы случайных чисел обеспечивают одинаковый входной поток клиентов
    # для корректного сравнительного анализа стратегий снабжения
    client_rng = random.Random(seed)
    timer_rng = random.Random(seed + C.TIMER_SEED_OFFSET)
    env = simpy.Environment()
    depot = Depot(env)

    azs_list = [Station(env, depot, f"АЗС-{i + 1}", "АЗС", C.AZS_CAP,
                        C.CHANNELS_AZS, strategy, travel) for i, travel in enumerate(C.AZS_TRAVEL)]
    mini_list = [Station(env, depot, f"ААЗС-{i + 1}", "ААЗС", C.MINI_CAP,
                         C.CHANNELS_MINI, strategy, travel) for i, travel in enumerate(C.MINI_TRAVEL)]

    for _ in range(C.N_TRK):
        rng = random.Random(client_rng.getrandbits(64))
        env.process(client_generator(env, rng, azs_list, mini_list, scenario))
    if strategy == "time":
        for st in azs_list + mini_list:
            env.process(station_timer(env, timer_rng, st))

    env.run(until=C.SIM_DAYS * C.DAY)
    return azs_list + mini_list, depot
