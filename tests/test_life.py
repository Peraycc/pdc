"""Стенд «неделя за минуту»: жизнь без модели и сети, проверка правил мира.

    python tests/test_life.py            (3 жизни по 3 недели)
    python tests/test_life.py 10 28      (10 жизней по 4 недели)
"""
import collections
import random
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pur.character import World  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.sim.engine import LifeSim, in_hours  # noqa: E402
from pur.store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")


def live(seed, days, start=datetime(2026, 11, 7, 3, 0, tzinfo=TZ), clear_nights=False):
    clock = FakeClock(start)
    store = Store(":memory:")
    store.run("INSERT INTO instances(owner_id, created) VALUES(1, 0)")
    sim = LifeSim(World(ROOT / "worlds" / "pur01"), store, clock, rng=random.Random(seed))
    if clear_nights:  # ясная морозная погода — чтобы проверить звёзды
        sim.weather.at = lambda ts: {"temp": -4, "precip": 0.0, "clouds": 10, "wind": 2, "snow": 0.05,
                                     "code": 0, "real": False}
    timeline, charges = [], []
    for _ in range(days * 24 * 4):
        clock.advance(900)
        sim.step(1)
        st = sim.get(1)
        charges.append(st["charge"])
        for x in st["timeline"]:
            if not timeline or x[0] > timeline[-1][0]:
                timeline.append(x)
    return sim, store, timeline, charges


def main(n=3, days=21):
    ok = []

    def check(c, w):
        ok.append(bool(c))
        print(("✓ " if c else "✗ ") + w)

    total = collections.Counter()
    for seed in range(1, n + 1):
        sim, store, tl, charges = live(seed, days)
        acts = collections.Counter(x[2] for x in tl)
        total.update(acts)
        nights = [x for x in tl if x[2] == "sleep"][1:]  # первая «ночь» — момент старта
        bad_sleep = [x for x in nights if not (0.9 <= sim.hour(x[0]) <= 2.7 and 8.7 <= sim.hour(x[1]) <= 9.3)]
        check(len(nights) >= days - 2 and not bad_sleep,
              f"[{seed}] спит каждую ночь примерно 01–09 ({len(nights)} ночей, отклонений {len(bad_sleep)})")
        check(min(charges) > 5, f"[{seed}] заряд не падает до нуля (минимум {min(charges):.0f}%)")
        outdoor = [x for x in tl if x[2] in ("traps", "walk")]
        dark_out = [x for x in outdoor if not sim.daylight(x[0] + 60)]
        check(not dark_out, f"[{seed}] в лес и поле — только засветло ({len(outdoor)} выходов)")
        traps = [x for x in tl if x[2] == "traps"]
        check(days / 4 <= len(traps) <= days / 1.8, f"[{seed}] фотоловушки раз в 2–3 дня ({len(traps)} за {days} дн.)")
        cleans = [x for x in tl if x[2] == "clean"]
        bad_clean = [x for x in cleans if sim.day_type(x[0]) != "studio_on" or not in_hours(sim.hour(x[0]), [21, 23])]
        studio_days = days * 5 / 7
        check(not bad_clean and studio_days * 0.35 <= len(cleans) <= studio_days * 0.65,
              f"[{seed}] уборка через рабочий день, 21–23 ({len(cleans)} за ~{studio_days:.0f} рабочих дн.)")
        bigs = [x for x in tl if x[2] == "clean_big"]
        check(days // 7 - 1 <= len(bigs) <= days // 7 + 1 and all(sim.day_type(x[0]) == "studio_off" for x in bigs),
              f"[{seed}] генеральная уборка раз в неделю в выходной студии ({len(bigs)})")
        in_studio = [x for x in tl if x[4] == "studio" and sim.studio_busy(x[0] + 60)]
        check(not in_studio, f"[{seed}] в студию — только когда там пусто")
        ev = store.all("SELECT kind, text, ts, place FROM events")
        check(len(ev) > days * 2, f"[{seed}] событий в журнале: {len(ev)}")
        parcels = [e for e in ev if e["kind"] == "misha_parcel"]
        check(all(sim.misha_here(e["ts"]) for e in parcels), f"[{seed}] посылки — только когда Миша в студии ({len(parcels)})")
        st = sim.get(1)
        done = [k for k, p in st["projects"].items() if p.get("done")]
        check(done, f"[{seed}] проекты движутся (закончены: {', '.join(done)})")
        check(len(acts) >= 10, f"[{seed}] разнообразие: {len(acts)} разных занятий")

    sim, store, tl, _ = live(99, 14, clear_nights=True)
    stars = [x for x in tl if x[2] == "stars"]
    check(stars and all(sim.dark(x[0] + 60) for x in stars) and len(stars) <= 8,
          f"в ясные ночи бывают звёзды, только в темноте ({len(stars)} за 2 недели)")
    sim, store, tl, _ = live(5, 7)
    check(not [x for x in tl if x[2] == "stars"], "в пасмурном ноябре звёзд нет")

    # доступность: когда она увидит сообщение
    sim, store, tl, _ = live(3, 3)
    clock = sim.clock
    st = sim.get(1)
    probe = collections.defaultdict(list)
    for _ in range(4 * 24 * 4):
        clock.advance(900)
        sim.step(1)
        st = sim.get(1)
        act = st["act"]["id"]
        at, reason, mode = sim.availability(1, clock.time())
        probe[act].append((at - clock.time()) / 60)
        if act == "sleep":
            assert at >= st["act"]["end"], "во сне увидит только после пробуждения"
        place = sim.place_at(st, clock.time())
        if place == "lake":
            assert mode == "none" and at > clock.time() + 60, "у озера связи нет"
        if act in ("series", "film", "game", "book", "solder", "clean"):
            assert at <= st["act"]["end"] + 3 * 60, "после занятия — точно увидит"
    summary = {k: f"{sum(v) / len(v):.0f}" for k, v in probe.items() if v}
    check(True, f"задержка «увидела» по занятиям, мин в среднем: {summary}")
    sim.begin_chat(1, clock.time())
    at, _, mode = sim.availability(1, clock.time())
    check(mode == "chat" and at == clock.time(), "во время переписки отвечает сразу")
    if st["act"]["id"] != "sleep":
        end_before = st["act"]["end"]
        clock.advance(300)
        sim.step(1)
        st = sim.get(1)
        check(st["act"] and st["act"]["end"] >= end_before + 299 or st["act"]["id"] == "chat",
              "переписка ставит занятие на паузу")
    # расписание проверок телефона: одно на занятие, пульт и доставка видят одно и то же (8 ноября: «9 мин» прыгало)
    sim, store, tl, _ = live(7, 2)
    clock = sim.clock
    stable = steady = warm_ok = walk_ok = 0
    for _ in range(4 * 24 * 2):
        clock.advance(900)
        sim.step(1)
        a1 = sim.availability(1, clock.time())
        a2 = sim.availability(1, clock.time())
        stable += a1 == a2
        if a1[2] in ("glance", "hands", "weak", "free") and a1[0] - clock.time() > 120:
            later = sim.availability(1, clock.time() + 60)
            steady += abs(later[0] - a1[0]) < 1   # через минуту — тот же момент, ждать на минуту меньше
        act = sim.get(1)["act"]
        if act and act["id"] == "walk" and sim.place_at(sim.get(1), clock.time()) == "fields":
            walk_ok += a1[0] - clock.time() <= 4 * 60
    check(stable == 4 * 24 * 2, "повторный запрос — то же время (пульт не прыгает)")
    check(steady > 0, f"«увидит через N мин» честно убывает ({steady} проверок)")
    # после живой переписки поглядывает чаще
    st = sim.get(1)
    while not st["act"] or st["act"]["id"] not in ("study_el", "study_ph", "news", "idle", "walk"):
        clock.advance(600)
        sim.step(1)
        st = sim.get(1)
    t = clock.time()
    cold = sim.availability(1, t + 60)[0] - (t + 60)
    sim.begin_chat(1, t, minutes=0.5)
    clock.advance(60)
    sim.step(1)
    hot = sim.availability(1, clock.time())[0] - clock.time()
    check(hot <= max(cold, 60) and hot <= 0.4 * 20 * 60 + 1,
          f"после переписки поглядывает чаще: {hot / 60:.1f} мин (без неё {cold / 60:.1f})")

    lines = sim.describe(1)
    check(any("заряд" in x for x in lines) and any("за окном" in x for x in lines), "описание жизни для промпта")
    print("\n".join("   " + x for x in lines))

    print("\nЗанятий за всё время:", ", ".join(f"{k} {v}" for k, v in total.most_common()))
    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    a = [int(x) for x in sys.argv[1:3]]
    sys.exit(0 if main(*a) else 1)
