"""Проверка файлов мира TG Core v2.

python tools/check_world.py worlds/pur01           — проверить ссылки и вывести покрытие дня
python tools/check_world.py worlds/pur01 --sim 7   — ещё и прожить N дней грубой симуляцией без модели

Симуляция здесь — черновая: погода и свет условные (ноябрь), события не разыгрываются.
Её задача — поймать дыры в данных (час, когда нечем заняться; заряд, уходящий в ноль), а не заменить ядро.
"""
import random
import sys
from pathlib import Path

import yaml

CHAT_MODES = {"free", "glance", "after", "hands", "by_place", "asleep", "weak", "none"}
EFFECTS = {"end_activity", "go_home", "project_ok", "project_fail", "project_wait",
           "lake_frozen", "once_per_season"}
PICKS = {"fauna", "fauna_tracks", "strangers", "sky_constellation"}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def load(folder: Path) -> dict:
    data = {}
    for name in ["character", "world", "npcs", "activities", "day", "events",
                 "projects", "fauna", "tastes", "sky"]:
        path = folder / f"{name}.yaml"
        with open(path, encoding="utf-8") as f:
            data[name] = yaml.safe_load(f)
    return data


class Report:
    def __init__(self):
        self.errors, self.warnings = [], []

    def err(self, msg):
        self.errors.append(msg)

    def warn(self, msg):
        self.warnings.append(msg)


def as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def check(d: dict) -> Report:
    r = Report()
    ch, world, npcs = d["character"], d["world"], d["npcs"]["npcs"]
    acts = {a["id"]: a for a in d["activities"]["activities"]}
    events = {e["id"]: e for e in d["events"]["events"]}
    projects = {p["id"]: p for p in d["projects"]["projects"]}
    fauna = {f["id"]: f for f in d["fauna"]["fauna"]}
    places = set(world["places"])
    needs = set(ch["sim"]["needs"])
    labels = {l["name"] for l in ch["sim"]["mood"]["labels"]}
    traps = {t["id"]: t for t in world["traps"]}
    spots = {t["spot"] for t in world["traps"]} | {"fields"}

    # --- карточка
    froms = [s["from"] for s in ch["bond"]["stages"]]
    if froms != sorted(froms) or froms[0] != 0:
        r.err(f"этапы отношения не по порядку или не с нуля: {froms}")
    ats = [b["at"] for b in ch["story"]["beats"]]
    if ats != sorted(ats):
        r.err(f"сюжет не по порядку: {ats}")
    for b in ch["story"]["beats"]:
        if b.get("requires_log") and b["requires_log"] not in acts:
            r.err(f"сюжет {b['id']}: requires_log={b['requires_log']} — нет такого занятия")
    for s in ch["bond"]["stages"]:
        for key in ["prompt", "examples", "react_emoji", "mood_base", "typing"]:
            if key not in s:
                r.err(f"этап {s['name']}: нет поля {key}")

    # --- мир
    for a, b, _ in world["paths"]:
        for p in (a, b):
            if p not in places:
                r.err(f"путь: нет места {p}")
    for t in world["traps"]:
        if t["place"] not in places:
            r.err(f"ловушка {t['id']}: нет места {t['place']}")
        if t.get("from_project") and t["from_project"] not in projects:
            r.err(f"ловушка {t['id']}: нет проекта {t['from_project']}")

    # --- NPC
    for n in npcs:
        for rule in n.get("routine", []):
            for p in as_list(rule["at"]):
                if p not in places:
                    r.err(f"NPC {n['id']}: нет места {p}")
        for e in n.get("events", []):
            if e not in events:
                r.err(f"NPC {n['id']}: нет события {e}")

    # --- занятия
    step_acts = set()
    for p in projects.values():
        if p.get("activity"):
            step_acts.add(p["activity"])
        for s in p.get("steps", []):
            if s.get("activity"):
                step_acts.add(s["activity"])
    for a in acts.values():
        for p in as_list(a.get("place")):
            if p != "here" and p not in places:
                r.err(f"занятие {a['id']}: нет места {p}")
        for p in a.get("route", []):
            if p not in places:
                r.err(f"занятие {a['id']}: маршрут — нет места {p}")
        mode = a.get("chat", {}).get("mode")
        if mode not in CHAT_MODES:
            r.err(f"занятие {a['id']}: режим переписки {mode}?")
        for k in a.get("needs", {}):
            if k not in needs:
                r.err(f"занятие {a['id']}: потребность {k}?")
        for k in a.get("mood_weight", {}):
            if k not in labels:
                r.err(f"занятие {a['id']}: метка настроения {k}?")
        for e in a.get("events", []):
            if e not in events:
                r.err(f"занятие {a['id']}: нет события {e}")
        if a.get("needs_project") and a["needs_project"] not in step_acts:
            r.err(f"занятие {a['id']}: ни один проект не даёт шагов для {a['needs_project']}")

    # --- день
    day = d["day"]
    for f in day["fixed"] + day["duties"]:
        if f["activity"] not in acts:
            r.err(f"день: нет занятия {f['activity']}")
    for dtype, blocks in day["blocks"].items():
        if dtype not in world["calendar"]["day_types"]:
            r.err(f"день: тип {dtype}?")
        for b in blocks:
            for k in b.get("boost", {}):
                if k not in acts:
                    r.err(f"день {dtype}/{b['name']}: нет занятия {k}")

    # --- события
    referenced = set()
    for a in acts.values():
        referenced |= set(a.get("events", []))
    for n in npcs:
        referenced |= set(n.get("events", []))
    for e in events.values():
        for o in e.get("outcomes", []):
            referenced.add(o["event"])
            if o["event"] not in events:
                r.err(f"событие {e['id']}: исход {o['event']} не найден")
        for a in as_list(e.get("during")):
            if a not in acts:
                r.err(f"событие {e['id']}: нет занятия {a}")
        for x in e.get("effects", []):
            if x not in EFFECTS:
                r.err(f"событие {e['id']}: эффект {x}?")
        if e.get("pick") and e["pick"] not in PICKS:
            r.err(f"событие {e['id']}: pick={e['pick']}?")
        if "significance" not in e and e.get("pick") != "fauna" and "outcomes" not in e:
            r.warn(f"событие {e['id']}: нет значимости")
    for e in events.values():
        if not e.get("during") and not e.get("trigger") and e["id"] not in referenced:
            r.warn(f"событие {e['id']}: ни занятие, ни условие его не вызывает")
    for p in projects.values():
        for s in p.get("steps", []):
            if s.get("ends_with") and s["ends_with"] not in events:
                r.err(f"проект {p['id']}/{s['id']}: нет события {s['ends_with']}")

    # --- проекты
    for pid, st in d["projects"]["initial_state"].items():
        if pid not in projects:
            r.err(f"начальное состояние: нет проекта {pid}")
            continue
        ids = [s["id"] for s in projects[pid].get("steps", []) + projects[pid].get("chapters", [])]
        if st["step"] not in ids:
            r.err(f"начальное состояние {pid}: нет шага {st['step']}")
    for p in projects.values():
        start = p.get("start")
        if isinstance(start, dict):
            for a in start.get("after", []):
                if a not in projects:
                    r.err(f"проект {p['id']}: after={a}?")
        for s in p.get("steps", []):
            if s.get("activity") and s["activity"] not in acts:
                r.err(f"проект {p['id']}/{s['id']}: нет занятия {s['activity']}")
            if s.get("on_fail") and s["on_fail"] not in [x["id"] for x in p["steps"]]:
                r.err(f"проект {p['id']}/{s['id']}: on_fail={s['on_fail']}?")
        if p.get("done", {}).get("unlock_trap") and p["done"]["unlock_trap"] not in traps:
            r.err(f"проект {p['id']}: нет ловушки {p['done']['unlock_trap']}")

    # --- фауна
    fd = d["fauna"]
    for f in fauna.values():
        months = fd[f["months"]] if isinstance(f["months"], str) else f["months"]
        if not set(months) <= set(range(1, 13)):
            r.err(f"фауна {f['id']}: месяцы {months}")
        for s in f["spots"]:
            if s not in spots:
                r.err(f"фауна {f['id']}: место {s}?")
    for t in fd["tracks_from"]:
        if t not in fauna:
            r.err(f"следы: нет зверя {t}")
    for t in world["traps"]:
        month = 11
        pool = [f for f in fauna.values()
                if t["spot"] in f["spots"]
                and month in (fd[f["months"]] if isinstance(f["months"], str) else f["months"])]
        if len(pool) < 4:
            r.warn(f"ловушка {t['id']} в ноябре: всего {len(pool)} видов")
    return r


# ---------------------------------------------------------------------------
def in_hours(h, rng):
    a, b = rng
    return a <= h < b or a <= h + 24 < b


def day_type(world, wd):
    for k, days in world["calendar"]["day_types"].items():
        if DAYS[wd] in days:
            return k


def coverage(d):
    acts = d["activities"]["activities"]
    world = d["world"]
    print("\nПокрытие дня (кто может быть выбран планировщиком; без погоды и света):")
    for dtype in world["calendar"]["day_types"]:
        print(f"  {dtype}:")
        blocks = d["day"]["blocks"][dtype]
        for h in range(9, 25):
            hh = h + 0.5
            names = []
            for a in acts:
                if a.get("trigger") in ("external", "duty"):
                    continue
                w = a.get("when", {})
                if "hours" in w and not in_hours(hh, w["hours"]):
                    continue
                if w.get("days") and w["days"] != dtype:
                    continue
                names.append(a["id"])
            block = next((b["name"] for b in blocks if in_hours(hh, b["hours"])), "—")
            print(f"    {h % 24:02d}:30 [{block:5}] {', '.join(names) if names else '!!! пусто'}")


def simulate(d, days, seed=1):
    """Грубая проверка чисел: ноябрь, светло 8–16:20, −2°, ясно через ночь."""
    rnd = random.Random(seed)
    ch, world, day = d["character"], d["world"], d["day"]
    acts = {a["id"]: a for a in d["activities"]["activities"]}
    body = ch["sim"]["body"]
    charge = body["charge_start"]
    last = {}
    traps_due = 0.0
    log, min_charge = [], 100
    counts = {}
    nights_low = 0
    t = 9.0
    clean_toggle = True
    for dn in range(days):
        wd = (dn + 3) % 7          # начинаем с четверга
        dtype = day_type(world, wd)
        clear_night = rnd.random() < 0.4
        melancholy = rnd.random() < 0.25
        t = 9.0
        clean_today = dtype == "studio_on" and clean_toggle
        if dtype == "studio_on":
            clean_toggle = not clean_toggle
        big_today = dtype == "studio_off" and DAYS[wd] == "sun"
        line = [f"д{dn + 1} {DAYS[wd]} {dtype}:"]
        while t < 25:
            # обязанности
            choice = None
            if clean_today and 21 <= t < 23:
                choice, clean_today = "clean", False
            elif big_today and 11 <= t < 16:
                choice, big_today = "clean_big", False
            elif traps_due <= 0 and 10.5 <= t < 14 and charge >= acts["traps"]["when"]["charge_min"]:
                choice = "traps"
                traps_due = rnd.uniform(2, 3)
            elif charge < body["critical"] or (charge < body["low"] and in_hours(t, acts["recharge"]["when"]["hours"])):
                choice = "recharge"
            if not choice:
                block = next((b for b in day["blocks"][dtype] if in_hours(t, b["hours"])), {})
                cands = []
                for a in acts.values():
                    if a.get("trigger") in ("external", "duty"):
                        continue
                    w = a.get("when", {})
                    if "hours" in w and not in_hours(t, w["hours"]):
                        continue
                    if w.get("days") and w["days"] != dtype:
                        continue
                    if w.get("daylight") and not (8 <= t < 16.3):
                        continue
                    if w.get("dark") and (8 <= t < 17.5 or not clear_night):
                        continue
                    if charge < w.get("charge_min", 0):
                        continue
                    if a["id"] in last and t + dn * 24 - last[a["id"]] < a.get("cooldown_h", 0):
                        continue
                    if block.get("stay") and a.get("route"):
                        continue
                    wgt = a.get("weight", 0.5) * block.get("boost", {}).get(a["id"], 1)
                    if a["id"] == "recharge" and charge < body["recharge_want"]:
                        wgt = 1.5 + (body["recharge_want"] - charge) / 10
                    if melancholy:
                        wgt *= a.get("mood_weight", {}).get("меланхолия", 1)
                    cands.append((a["id"], wgt))
                if not cands:
                    log.append(f"  !!! {t:.1f}: нечем заняться")
                    t += 0.5
                    continue
                ids, ws = zip(*cands)
                choice = rnd.choices(ids, ws)[0]
            a = acts[choice]
            dur = rnd.uniform(*a.get("duration", [30, 60])) / 60
            if clean_today and t < 21 < t + dur:      # планировщик не начинает дело, которое съест уборку
                dur = max(0.25, 21 - t)
            drain = a.get("drain", body["drain_idle"])
            if drain > 0 and a.get("route"):
                drain *= 1.3       # холод снаружи
            charge = max(0, min(100, charge - drain * dur))
            min_charge = min(min_charge, charge)
            last[choice] = t + dn * 24
            counts[choice] = counts.get(choice, 0) + 1
            line.append(f"{int(t) % 24:02d}:{int(t % 1 * 60):02d} {choice}({charge:.0f})")
            t += dur
        if charge < body["low"]:
            nights_low += 1
        charge = 100               # ночь на зарядке
        traps_due -= 1
        log.append(" ".join(line))
    print(f"\nСимуляция {days} дн. (seed {seed}):")
    for l in log[:7]:
        print(" ", l)
    if len(log) > 7:
        print(f"  … ещё {len(log) - 7} дн.")
    print(f"  минимальный заряд: {min_charge:.0f}; дней, закончившихся ниже {body['low']}: {nights_low} из {days}")
    print("  раз за период:", ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])))


def main():
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "worlds/pur01")
    d = load(folder)
    r = check(d)
    for e in r.errors:
        print("ОШИБКА:", e)
    for w in r.warnings:
        print("внимание:", w)
    print(f"\nОшибок: {len(r.errors)}, замечаний: {len(r.warnings)}")
    coverage(d)
    if "--sim" in sys.argv:
        n = int(sys.argv[sys.argv.index("--sim") + 1])
        simulate(d, n)
    sys.exit(1 if r.errors else 0)


if __name__ == "__main__":
    main()
