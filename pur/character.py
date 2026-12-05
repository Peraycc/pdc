"""Мир и карточка персонажа из worlds/<мир>/*.yaml. Файлы можно править на ходу — подхватятся сами."""
import logging
from pathlib import Path

import yaml

log = logging.getLogger("character")
TEMPO_KEYS = ("reply_speed", "initiative", "followup", "talk")


class World:
    """Все YAML-файлы мира. character — карточка, остальное (места, занятия…) нужно с этапа M2."""

    FILES = ("character", "world", "day", "npcs", "activities", "events", "projects",
             "fauna", "sky", "tastes")

    def __init__(self, folder):
        self.folder = Path(folder)
        self._mtimes = {}
        self.data = {}
        self.load()

    def _stamp(self):
        return {f: (self.folder / f"{f}.yaml").stat().st_mtime
                for f in self.FILES if (self.folder / f"{f}.yaml").exists()}

    def load(self):
        data = {}
        for f in self.FILES:
            p = self.folder / f"{f}.yaml"
            data[f] = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
        self.data = data
        self._mtimes = self._stamp()
        self.character = Character(data["character"], data.get("day") or {})

    def refresh(self):
        try:
            if self._stamp() != self._mtimes:
                self.load()
                log.info("мир %s перечитан", self.folder.name)
        except Exception as e:
            self._mtimes = self._stamp()
            log.warning("мир не читается (%s), оставляю прежнюю версию", e)

    def __getitem__(self, key):
        return self.data.get(key) or {}


class Character:
    def __init__(self, data, day=None):
        self.data = data or {}
        self.id = self.data.get("id", "pur")
        self.name = self.data.get("name", "Пур")
        sleep = next((b for b in (day or {}).get("fixed", []) if b.get("activity") == "sleep"), None)
        night = (self.data.get("sim") or {}).get("body", {}).get("night_charge", {})
        hours = (sleep or {}).get("hours") or [night.get("from", 1), night.get("to", 9)]
        self.sleep_from, self.sleep_to = float(hours[0]) % 24, float(hours[1]) % 24

    def get(self, key, default=None):
        return self.data.get(key, default)

    # --- сон ---
    def is_asleep(self, hour: float) -> bool:
        a, b = self.sleep_from, self.sleep_to
        if a == b:
            return False
        return a <= hour < b if a < b else (hour >= a or hour < b)

    # --- отношение ---
    @property
    def bond_cfg(self):
        b = self.data.get("bond")
        return b if isinstance(b, dict) and b.get("stages") else {}

    @property
    def bond_start(self):
        return float(self.bond_cfg.get("start", 0))

    @property
    def bond_step(self):
        return float(self.bond_cfg.get("max_step", 6))

    def stages(self):
        return sorted(self.bond_cfg.get("stages", []), key=lambda s: s.get("from", 0))

    def stage(self, bond):
        cur = None
        for st in self.stages():
            if bond >= st.get("from", 0):
                cur = st
        return cur or (self.stages() or [{}])[0]

    def tempo(self, bond):
        """Множители темпа этапа; между этапами плавно перетекают."""
        stages = self.stages()
        if not stages:
            return {k: 1.0 for k in TEMPO_KEYS}
        cur = self.stage(bond)
        i = stages.index(cur)
        nxt = stages[i + 1] if i + 1 < len(stages) else None
        out = {}
        for k in TEMPO_KEYS:
            a = float(cur.get(k, 1.0))
            if nxt and k in nxt:
                span = max(nxt.get("from", 0) - cur.get("from", 0), 1)
                t = min(max((bond - cur.get("from", 0)) / span, 0), 1)
                a += (float(nxt[k]) - a) * t
            out[k] = a
        return out

    def typing_at(self, bond):
        base = self.data.get("typing") if isinstance(self.data.get("typing"), dict) else {}
        extra = self.stage(bond).get("typing") or {}
        return dict(base, **extra)

    def react_emoji_at(self, bond):
        lst = self.stage(bond).get("react_emoji") or self.data.get("react_emoji") or []
        return [e.replace("️", "") for e in lst if isinstance(e, str)]

    @property
    def story_beats(self):
        st = self.data.get("story") or {}
        return sorted([b for b in st.get("beats", []) if b.get("id")], key=lambda b: b.get("at", 0))

    @property
    def rare(self):
        r = self.data.get("rare")
        return r if isinstance(r, dict) else {}

    @property
    def aliases(self):
        names = {self.name.lower()}
        names |= {a.lower() for a in self.data.get("aliases", [])}
        return names

    def describe(self) -> str:
        d = self.data
        lines = [f"Тебя зовут {self.name}."]
        for key, title in [("bio", "Кто ты"), ("world_prompt", "Твой мир"),
                           ("personality", "Характер"), ("speech", "Как ты пишешь"),
                           ("interests", "Что ты любишь"), ("dislikes", "Что тебя раздражает"),
                           ("reactions", "Как ты ведёшь себя в разных ситуациях")]:
            v = d.get(key)
            if not v:
                continue
            if isinstance(v, list):
                v = "\n" + "\n".join(f"- {x}" for x in v) if key == "reactions" else "; ".join(v)
            lines.append(f"{title}: {str(v).strip()}")
        if d.get("examples"):
            lines.append("Примеры твоих сообщений (стиль, не копируй дословно):\n"
                         + "\n".join(f"— {e}" for e in d["examples"]))
        return "\n".join(lines)
