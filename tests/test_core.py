"""Стенд ядра без сети: две поддельные платформы, поддельная модель, поддельные часы.

    python tests/test_core.py
"""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(OWNER_TG="111", OWNER_DISCORD="222", TG_ALLOWED_IDS="111", DISCORD_ALLOWED_IDS="222,333",
                  TG_ADMIN_IDS="111", DISCORD_ADMIN_IDS="222", FAST_MODE="0", LLM_API_KEY="x")
for _dk in ("DESKTOP_VISION", "DESKTOP_AUTO_SEC", "DESKTOP_WINDOW_ONLY", "DESKTOP_BLOCKLIST"):
    os.environ.pop(_dk, None)

from pur.app import build  # noqa: E402
from pur.clock import FakeClock  # noqa: E402
from pur.platforms.base import Incoming, Platform  # noqa: E402
from pur.store import Store  # noqa: E402


class FakePlatform(Platform):
    def __init__(self, name, react_ok=True):
        super().__init__()
        self.name, self.sent, self.reactions, self.typings, self.presence = name, [], [], 0, None
        self.n, self.react_ok, self.fail = 1000, react_ok, False

    async def send(self, chat_id, text, reply_to=None, markup=None):
        if self.fail:
            raise RuntimeError("sendMessage: нет связи с Telegram (ConnectTimeout)")
        self.n += 1
        self.sent.append((chat_id, text, reply_to))
        return str(self.n)

    async def typing(self, chat_id):
        self.typings += 1

    def can_react(self, emoji):
        return self.react_ok

    async def react(self, chat_id, msg_id, emoji):
        self.reactions.append((chat_id, msg_id, emoji))
        return True

    async def set_presence(self, status, text=""):
        self.presence = (status, text)


class FakeLLM:
    def __init__(self):
        self.calls, self.queue = [], []
        self._bg_n = 0
        self._study_n = 0
        self._chapter_n = 0
        self._creative_n = 0
        self._cf_n = 0
        self._fc_n = 0
        self.s2_calls = 0
        self._res_n = 0
        self._ing_n = 0
        self._cal_n = 0
        self.vision_reply = "В VS Code открыт файл main.py с кодом тестов."

    def chain(self, role):
        if role == "embed":
            return []
        class P:
            name = "fake"
        return [("fake-model", P())]

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        if role == "vision":
            return self.vision_reply
        if role == "smart":
            sys_p = messages[0]["content"] if messages and isinstance(messages[0].get("content"), str) else ""
            prompt = messages[-1]["content"] if isinstance(messages[-1]["content"], str) else ""
            if "[BG_THOUGHT]" in sys_p or "[BG_THOUGHT]" in prompt:
                self._bg_n += 1
                pool = [
                    "Интересно проверить осциллографом старую плату усиления на столе.",
                    "Зимой фотоловушка у дальнего ручья чаще ловит хитрых лисиц.",
                    "Надо перебрать коробку с редкими резисторами и подписать номиналы.",
                    "Любопытно сравнить два советских радиоприёмника на коротких волнах.",
                    "Хочется разобрать задачи по оптике до завтрашнего вечера.",
                    "Странно, почему батарея в мороз теряет процент заметно быстрее.",
                    "Забавно наблюдать за воробьями у кормушки во время снегопада.",
                    "Полезно записать порядок шагов для сборки корпуса в блокнот.",
                    "Приятно, когда в студии тихо и слышен ровный гул трансформатора.",
                    "Стоит протереть линзу на переносной камере мягкой салфеткой.",
                    "Классно было бы дорешать начатую шахматную задачку с конём.",
                    "Важно проверить защёлку на окне перед сильным северным ветром.",
                    "Здорово, что нашлась запасная клемма для нового блока питания.",
                    "Удивительно, насколько рано зажигается фонарь за забором в ноябре.",
                ]
                txt = pool[(self._bg_n - 1) % len(pool)]
                return json.dumps({
                    "thought": txt, "salience": 0.62, "share_worthy": False,
                    "workspace_note": txt[:100], "goal_hint": "",
                }, ensure_ascii=False)
            if "[GOAL_REVIEW]" in sys_p or "[GOAL_REVIEW]" in prompt:
                return json.dumps({"add": [], "update": [], "focus_project": ""}, ensure_ascii=False)
            if "[CONSOLIDATE]" in sys_p or "[CONSOLIDATE]" in prompt:
                return json.dumps({
                    "episode": "Насыщенный день: общались сразу в двух мессенджерах и разобрались с делами.",
                    "beliefs_add": [{"domain": "social", "rule": "Он ценит живые короткие ответы без формальностей", "confidence": 0.65}],
                    "beliefs_update": [],
                    "goal_seeds": [],
                }, ensure_ascii=False)
            if "[MC_PLAN]" in sys_p or "[MC_PLAN]" in prompt:
                return json.dumps({"done": True, "abort": False, "summary": "выполнено", "skill": "", "params": {}, "expected": "", "lesson": ""}, ensure_ascii=False)
            if "[STUDY_STEP]" in sys_p or "[STUDY_STEP]" in prompt:
                self._study_n += 1
                return json.dumps({
                    "summary": f"Разобрала учебную тему #{self._study_n} своими словами и уточнила детали.",
                    "closed_gaps": [],
                    "new_gaps": [f"уточнить практический предел #{self._study_n}"],
                    "recall_quality": 4,
                    "links": [],
                    "hypothesis": {
                        "statement": f"Практическая проверка темы #{self._study_n} ускоряет запоминание",
                        "prediction": "следующее повторение пройдёт увереннее",
                    },
                    "workspace_note": f"повторила учебную тему #{self._study_n}",
                }, ensure_ascii=False)
            if "[CHAPTER_CONSOLIDATE]" in sys_p or "[CHAPTER_CONSOLIDATE]" in prompt:
                self._chapter_n += 1
                return json.dumps({
                    "title": f"Глава недели #{self._chapter_n}: пайка и разговоры",
                    "summary": "Спокойно возилась со своими проектами, следила за ловушками и тепло общалась с ним по вечерам.",
                    "themes": ["пайка", "фотоловушки", "разговоры"],
                    "growth_notes": "Научилась лучше улавливать его усталость и темп беседы.",
                }, ensure_ascii=False)
            if "[CREATIVE_STEP]" in sys_p or "[CREATIVE_STEP]" in prompt:
                self._creative_n += 1
                return json.dumps({
                    "title": f"Мини-заметка #{self._creative_n}",
                    "kind": "note",
                    "step_done": 0,
                    "artifact_append": f"Набросок #{self._creative_n}: проверила схему антенны и записала наблюдения.",
                    "finished": self._creative_n >= 2,
                    "new_steps": ["дописать вывод"],
                    "workspace_note": f"продвинула заметку #{self._creative_n}",
                }, ensure_ascii=False)
            if "[COUNTERFACTUAL]" in sys_p or "[COUNTERFACTUAL]" in prompt:
                self._cf_n += 1
                return json.dumps({
                    "best_option": "ответить спокойно, коротко и с поддержкой",
                    "risk": 0.25,
                    "avoid": ["резкий тон"],
                    "hint": "Лучше ответить мягко и без давления.",
                }, ensure_ascii=False)
            if "[FACT_CHECK]" in sys_p or "[FACT_CHECK]" in prompt:
                self._fc_n += 1
                return json.dumps({
                    "verdict": "verified",
                    "reliability": 0.88,
                    "evidence": "Подтверждено справочными данными и поиском.",
                }, ensure_ascii=False)
            if "[SYSTEM2_DEBATE]" in sys_p or "[SYSTEM2_DEBATE]" in prompt:
                self.s2_calls += 1
                return json.dumps({
                    "logic": "Разложить задачу по шагам и опереться на реальные факты из контекста.",
                    "critic": "Не звучать назидательно и не перегружать деталями.",
                    "empathy": "Учитывать настрой собеседника и отвечать по-человечески.",
                    "synthesis": "Дать ясный и взвешенный ответ с живыми примерами и бережным тоном.",
                    "tone_hint": "ясно и доброжелательно",
                }, ensure_ascii=False)
            if "[RESEARCH_PLAN]" in sys_p or "[RESEARCH_PLAN]" in prompt:
                self._res_n += 1
                return json.dumps({
                    "queries": ["схема принцип работы особенности"],
                    "focus": "уточнить базовый принцип",
                    "stop": False,
                }, ensure_ascii=False)
            if "[RESEARCH_SYNTH]" in sys_p or "[RESEARCH_SYNTH]" in prompt:
                return json.dumps({
                    "summary": "Свела результаты исследования: разобрала принцип работы и практические ограничения.",
                    "concepts": [{
                        "name": "Исследованный узел",
                        "domain": "tech",
                        "summary": "Ключевой элемент, разобранный в ходе многошагового исследования.",
                        "gaps": [],
                    }],
                    "links": [],
                    "claims": [{
                        "claim": "Устойчивость схемы зависит от точной настройки обратной связи",
                        "reliability": 0.86,
                        "evidence": "результат поиска и синтеза",
                    }],
                    "gaps_left": [],
                    "done": True,
                }, ensure_ascii=False)
            if "[DOC_INGEST]" in sys_p or "[DOC_INGEST]" in prompt:
                self._ing_n += 1
                return json.dumps({
                    "title": f"Разобранный документ #{self._ing_n}",
                    "summary": "Краткая выжимка присланного материала с ключевыми понятиями.",
                    "concepts": [{
                        "name": f"Термин из документа #{self._ing_n}",
                        "domain": "tech",
                        "summary": "Ключевое понятие, извлечённое из документа.",
                        "gaps": [],
                    }],
                    "claims": [{
                        "claim": "Керамические конденсаторы хорошо фильтруют высокочастотные помехи",
                        "reliability": 0.8,
                    }],
                    "calc_expressions": [],
                }, ensure_ascii=False)
            if "[CALIBRATE_STYLE]" in sys_p or "[CALIBRATE_STYLE]" in prompt:
                self._cal_n += 1
                return json.dumps({
                    "params": {
                        "verbosity": -0.3 if self._cal_n % 2 == 1 else 0.15,
                        "humor": 0.50,
                        "analogy_depth": 0.55,
                        "curiosity_rate": 1.05,
                        "directness": 0.55,
                    },
                    "changelog": f"Калибровка #{self._cal_n}: подстроила лаконичность и тон.",
                }, ensure_ascii=False)
            if "дневник" in prompt:
                return "Сегодня он написал мне сразу в двух местах, и я почти не перегрелась."
            return json.dumps({"summary": "Он вернулся, болтали про лес.", "new_facts": ["любит хвойный лес"],
                               "mood": "радостная", "bond": 2, "people": {}}, ensure_ascii=False)
        if self.queue:
            r = self.queue.pop(0)
            return r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
        return json.dumps({"thought": "ответлю", "decision": "reply", "messages": [{"text": "привет."}]})

    def stats(self, since):
        return []

    async def close(self):
        pass


class NoSearch:
    async def find(self, q):
        return "- результат: что-то нашлось"


def msg(platform, chat, user, text, kind="dm", n=[0], **kw):
    n[0] += 1
    return Incoming(platform=platform, chat_id=chat, chat_kind=kind, chat_title=kw.pop("title", "чат"),
                    user_id=user, user_name=kw.pop("name", "Алекс"), text=text, msg_id=str(n[0]), **kw)


async def settle(mind, clock, seconds=60):
    """Даём задачам доработать: время двигается, сон не ждёт по-настоящему."""
    for _ in range(3000):
        await asyncio.sleep(0)
        if not any(not t.done() for t in mind.tasks):
            break
    clock.advance(seconds)


async def main():
    import random
    random.seed(7)
    tz = ZoneInfo("Europe/Moscow")
    clock = FakeClock(datetime(2026, 11, 6, 21, 0, tzinfo=tz))
    store = Store(":memory:")
    tg, dc = FakePlatform("telegram"), FakePlatform("discord")
    llm = FakeLLM()
    mind, life = build({"telegram": tg, "discord": dc}, clock=clock, store=store, llm=llm, search=NoSearch(),
                       rng=random.Random(7))
    # в этих сценариях она свободна (кроме сна); настоящая занятость — в сценарии 12 и tests/test_life.py
    real_availability = mind.sim.availability

    def free(iid, now):
        at, reason, mode = real_availability(iid, now)
        return (at, reason, mode) if mode == "asleep" else (now, "", "free")
    mind.sim.availability = free
    ok = []

    def said(n=1):
        """Её последние реплики, как они записаны в память (без опечаток и сбоев)."""
        return [r["content"] for r in reversed(store.all(
            "SELECT content FROM messages WHERE role='assistant' ORDER BY id DESC LIMIT ?", n))]

    def check(cond, what):
        ok.append(bool(cond))
        print(("✓ " if cond else "✗ ") + what)

    def chat_calls():
        return [c for c in llm.calls if c[0] == "chat"]

    # 1. личка в Telegram: JSON-ответ, «печатает», реакция, действия
    llm.queue.append({"thought": "он вернулся", "decision": "reply", "reaction": "👀",
                      "messages": [{"text": "о. ты"}, {"text": "я тут ловушку чинила"}],
                      "actions": [{"type": "event", "text": "чинила ловушку на просеке", "significance": 2},
                                  {"type": "name", "text": "пуря"},
                                  {"type": "remember", "text": "в субботу он едет за город"},
                                  {"type": "promise", "minutes": 2, "text": "скину, что было на ловушке"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "привет, что делаешь?"))
    await settle(mind, clock, 5)
    await settle(mind, clock)
    check(tg.typings > 0 and len(tg.sent) >= 1 and "".join(said(2)).replace("\n", "").endswith("я тут ловушку чинила"),
          f"Telegram: ответ с «печатает» ({[t for _, t, _ in tg.sent]})")
    check(tg.reactions and tg.reactions[0][2] == "👀", "реакция поставлена")
    check(store.val("SELECT COUNT(*) FROM events WHERE text LIKE '%ловушку%'") == 1, "мелочь записана в журнал")
    check(store.val("SELECT nickname FROM relations") == "пуря", "имя от него сохранено")
    check(store.val("SELECT COUNT(*) FROM tasks WHERE kind='promise' AND status='open'") == 1, "обещание стало задачей")
    sysprompt = chat_calls()[0][1][0]["content"]
    check("Ситуация:" in sysprompt and "АЛекс" not in sysprompt, "промпт собран, блок «Ситуация» на месте")
    check("заряд:" in sysprompt and "за окном:" in sysprompt and "сейчас ты" in sysprompt, "в промпте — её жизнь сейчас (занятие, заряд, погода)")

    # 2. обещание выполняется через 2 минуты
    llm.queue.append({"thought": "обещала", "decision": "reply", "messages": [{"text": "на ловушке заяц. белый уже"}]})
    clock.advance(130)
    await life.tick()
    await settle(mind, clock)
    check("заяц" in said()[0], "обещание выполнено в срок")
    check("Пришло время сделать" in chat_calls()[-1][1][0]["content"], "в промпте — что она обещала")

    # 3. тот же человек пишет в Discord: тот же разговор и та же память
    before = len(chat_calls())
    llm.queue.append({"decision": "reply", "messages": [{"text": "о, ты и тут"}]})
    await mind.on_incoming(msg("discord", "D-dm", "222", "а я в дискорде"))
    await settle(mind, clock)
    check(dc.sent and said()[0] == "о, ты и тут", "Discord: ответ ушёл в Discord")
    check(store.val("SELECT COUNT(*) FROM convs WHERE kind='dm'") == 1, "личка одна на обе платформы")
    hist = json.dumps(chat_calls()[before][1], ensure_ascii=False)
    check("привет, что делаешь" in hist, "в Discord она помнит переписку из Telegram")
    check("Discord" in chat_calls()[before][1][0]["content"], "она знает, что сейчас Discord")

    # 4. «отвечу позже»
    llm.queue.append({"decision": "later", "later": {"minutes": 20, "why": "досматриваю серию"}})
    await mind.on_incoming(msg("discord", "D-dm", "222", "ты тут?"))
    await settle(mind, clock)
    n_sent = len(dc.sent)
    check(store.val("SELECT COUNT(*) FROM tasks WHERE kind='later' AND status='open'") == 1, "«позже» стало задачей")
    llm.queue.append({"decision": "reply", "messages": [{"text": "досмотрела. тут"}]})
    clock.advance(20 * 60 + 5)
    await life.tick()
    await settle(mind, clock)
    check(len(dc.sent) > n_sent and said()[0] == "досмотрела. тут", "через 20 мин ответила сама")
    check("ответить позже" in chat_calls()[-1][1][0]["content"], "в промпте — почему отвечает только сейчас")

    # 5. сервер Discord: канал не включён — только по обращению; посторонний без обращения — тишина
    n_calls = len(chat_calls())
    await mind.on_incoming(msg("discord", "chan1", "999", "всем привет", kind="group", name="Петя",
                               title="#общий", server="Клуб"))
    await settle(mind, clock)
    check(len(chat_calls()) == n_calls, "чужой канал без обращения — она молчит")
    llm.queue.append({"decision": "reply", "messages": [{"text": "м? я тут", "reply_to": "м1"}]})
    await mind.on_incoming(msg("discord", "chan1", "222", "пур, ты тут?", kind="group", name="Алекс",
                               title="#общий", server="Клуб", mentions_bot=True))
    await settle(mind, clock)
    check(said()[0] == "м? я тут" and dc.sent[-1][2], "по обращению ответила с reply на сообщение")
    check("на сервере «Клуб»" in chat_calls()[-1][1][0]["content"], "знает, на каком она сервере")

    # 6. команды: /here, /status, /link
    await mind.on_incoming(msg("discord", "chan1", "222", "!here", kind="group", title="#общий", server="Клуб"))
    await settle(mind, clock)
    check(store.val("SELECT enabled FROM chats WHERE ext_id='chan1'") == 1, "!here включил канал")
    await mind.on_incoming(msg("telegram", "111", "111", "/status"))
    await settle(mind, clock)
    check("отношение" in tg.sent[-1][1] and "telegram:" in tg.sent[-1][1] and "discord:" in tg.sent[-1][1],
          "/status: отношение и оба аккаунта")
    await mind.on_incoming(msg("discord", "D-dm2", "333", "/link"))
    await settle(mind, clock)
    code = dc.sent[-1][1].split()[1]
    friend_tg = mind.ident.user_for("telegram", "444", "Друг")
    await mind.commands.link(msg("telegram", "444", "444", f"/link {code}"), friend_tg, code)
    check(store.val("SELECT user_id FROM accounts WHERE ext_id='444'") ==
          store.val("SELECT user_id FROM accounts WHERE ext_id='333'"), "/link связал аккаунты друга")

    # 7. ночь: ночные сообщения ждут утра, утром отвечает с пометкой «проснулась»
    clock.t = datetime(2026, 11, 7, 2, 0, tzinfo=tz).timestamp()
    await life.tick()
    check(tg.presence == ("idle", "на ночной зарядке") and dc.presence[0] == "idle", "ночью статус «на зарядке»")
    await settle(mind, clock, 0)
    check(store.val("SELECT COUNT(*) FROM diary WHERE kind='day'") == 1, "ночью записан дневник")
    n_calls = len(llm.calls)
    await mind.on_incoming(msg("telegram", "111", "111", "спишь?"))
    await settle(mind, clock)
    check(len([c for c in llm.calls[n_calls:] if c[0] == "chat"]) == 0, "ночью не отвечает")
    cid_dm = store.val("SELECT id FROM convs WHERE kind='dm'")
    check(mind.conv_state(cid_dm).get("check_mode") == "asleep", "ночное сообщение ждёт, пока она проснётся")
    llm.queue.append({"decision": "reply", "messages": [{"text": "утро. я спала"}]})
    clock.t = datetime(2026, 11, 7, 9, 50, tzinfo=tz).timestamp()
    await life.tick()
    await settle(mind, clock)
    check(said()[0] == "утро. я спала", "утром ответила на ночное")
    check("только что проснулась" in chat_calls()[-1][1][0]["content"], "знает, что проснулась")
    night_call = chat_calls()[-1][1]
    check(any("02:0" in m["content"] and "спишь?" in m["content"] for m in night_call if m["role"] == "user"),
          "видит, когда пришло ночное сообщение")

    # 8. тревожное сообщение будит ночью
    clock.t = datetime(2026, 11, 8, 3, 0, tzinfo=tz).timestamp()
    await life.tick()
    llm.queue.append({"decision": "reply", "messages": [{"text": "я тут. что случилось? позвони кому-нибудь из близких"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "я не хочу больше жить"))
    await settle(mind, clock)
    check("я тут" in said()[0] and "█" not in tg.sent[-1][1], "тревожное сообщение — отвечает сразу, даже ночью, без сбоев")

    # 9. модель вернула не JSON — всё равно работает
    clock.t = datetime(2026, 11, 8, 14, 0, tzinfo=tz).timestamp()
    await life.tick()
    llm.queue += ["ну такое\n\nя бы не стала", "опять не JSON"]  # и на повторную просьбу — не JSON
    await mind.on_incoming(msg("telegram", "111", "111", "как тебе идея?"))
    await settle(mind, clock)
    check("".join(said(2)).replace("\n", "").endswith("я бы не стала"), "ответ обычным текстом тоже доставлен")
    check(any("служебно: твой ответ не разобрался" in (c[1][-1]["content"] if isinstance(c[1][-1]["content"], str) else "")
              for c in chat_calls()[-3:]), "не JSON — модель попросили ответить ещё раз")
    llm.queue += ['{"thought": "т", "messages": [{"text": "сломанный, но спасён")], "actions": []}'] * 2  # и повтор сломан
    await mind.on_incoming(msg("telegram", "111", "111", "а так?"))
    await settle(mind, clock)
    check(said()[0] == "сломанный, но спасён" and not any('"messages"' in t for t in said(3)),
          "сломанный JSON — в переписку только текст, сам JSON никогда")

    # 10. рефлексия после сессии
    clock.advance(15 * 60)
    await life.tick()
    await settle(mind, clock)
    check(store.val("SELECT COUNT(*) FROM facts WHERE text='любит хвойный лес'") >= 1, "рефлексия добавила факт")
    check(any(r["reason"] == "reflect" for r in store.all("SELECT reason FROM bond_log")), "отношение выросло после разговора")

    # 11. Telegram не принял ответ — она не теряет его, а отвечает позже
    clock.t = datetime(2026, 11, 8, 15, 0, tzinfo=tz).timestamp()
    await life.tick()
    tg.fail = True
    llm.queue.append({"decision": "reply", "messages": [{"text": "сыграем, ага"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "сыграем партеечку?"))
    await settle(mind, clock, 5)
    cid = store.val("SELECT id FROM convs WHERE kind='dm'")
    st = mind.conv_state(cid)
    check(st.get("retry_at") and mind.last_user_id(cid) > st.get("answered_id", 0),
          "отправка не удалась — сообщение осталось неотвеченным, назначен повтор")
    tg.fail = False
    llm.queue.append({"decision": "reply", "messages": [{"text": "сыграем, ага"}]})
    clock.advance(70)
    await life.tick()
    await settle(mind, clock)
    check(said()[0] == "сыграем, ага" and not mind.conv_state(cid).get("retry_at"), "через минуту ответ дошёл")

    # 12. настоящая занятость: смотрит серию — увидит, когда серия кончится, и скажет об этом
    mind.sim.availability = real_availability
    clock.t = datetime(2026, 11, 8, 20, 0, tzinfo=tz).timestamp()
    iid = store.val("SELECT id FROM instances")
    mind.sim.step(iid)
    lst = mind.sim.get(iid)
    lst["chat_until"] = 0
    lst["act"] = None
    mind.sim.begin(iid, lst, "series", clock.t, clock.t + 50 * 60, extra={"episodes": 2})
    mind.sim.save(iid, lst)
    n_calls = len([c for c in llm.calls if c[0] == "chat"])
    await mind.on_incoming(msg("telegram", "111", "111", "что смотришь?"))
    await settle(mind, clock, 5)
    st = mind.conv_state(cid)
    check(st.get("check_at") and st.get("check_reason") == "досмотрела серию"
          and len([c for c in llm.calls if c[0] == "chat"]) == n_calls,
          f"смотрит серию — прочитает после неё (через {(st.get('check_at', 0) - clock.t) / 60:.0f} мин)")
    llm.queue.append({"decision": "reply", "messages": [{"text": "сериал один. серия кончилась"}]})
    clock.t = st["check_at"] + 10
    await life.tick()
    await settle(mind, clock)
    sp = [c for c in llm.calls if c[0] == "chat"][-1][1][0]["content"]
    check(said()[0] == "сериал один. серия кончилась" and "досмотрела серию" in sp and "смотришь сериал" in sp,
          "ответила после серии и знает, почему не сразу")
    check(mind.sim.get(iid)["chat_until"] > clock.t, "после ответа — живая переписка, серия на паузе")

    # 13. P0: посторонний не создаёт записи в БД и не ломает чужой инстанс; patch_state валидирует таблицу
    u_before = store.val("SELECT COUNT(*) FROM users")
    c_before = store.val("SELECT COUNT(*) FROM chats")
    i_before = store.val("SELECT COUNT(*) FROM instances")
    await mind.on_incoming(msg("telegram", "999", "999", "привет, я чужой", name="Чужой"))
    await mind.on_incoming(msg("telegram", "999", "999", "/start", name="Чужой"))
    await mind.on_incoming(msg("discord", "chan_x", "999", "пур, эй", kind="group", name="Чужой", mentions_bot=True))
    check(store.val("SELECT COUNT(*) FROM users") == u_before
          and store.val("SELECT COUNT(*) FROM chats") == c_before
          and store.val("SELECT COUNT(*) FROM instances") == i_before,
          "посторонний не создаёт записей в users/chats/instances")
    bad_tbl = False
    try:
        store.patch_state("facts", 1, x=1)
    except ValueError:
        bad_tbl = True
    check(bad_tbl, "patch_state отклоняет недопустимую таблицу")

    # 14. Когнитивная интеграция (Mind + Life + App + Commands + Audit)
    check(
        mind.cognition is not None
        and mind.cognition.mc_planner is not None
        and getattr(mind.cognition, "learning", None) is not None
        and getattr(mind.cognition, "skills", None) is not None
        and getattr(mind.cognition, "tom", None) is not None
        and getattr(mind.cognition, "reasoning", None) is not None
        and getattr(mind.cognition, "counterfactual", None) is not None
        and getattr(mind.cognition, "affect", None) is not None
        and getattr(mind.cognition, "narrative", None) is not None
        and getattr(mind.cognition, "epistemic", None) is not None
        and getattr(mind.cognition, "creative", None) is not None
        and getattr(mind.cognition, "sandbox", None) is not None
        and getattr(mind.cognition, "social", None) is not None
        and getattr(mind.cognition, "router", None) is not None
        and getattr(mind.cognition, "diagnostics", None) is not None
        and getattr(mind.cognition, "event_bus", None) is not None
        and getattr(mind.cognition, "deliberation", None) is not None
        and getattr(mind.cognition, "research", None) is not None
        and getattr(mind.cognition, "prospective", None) is not None
        and getattr(mind.cognition, "calibration", None) is not None
        and getattr(mind.cognition, "ingestion", None) is not None
        and getattr(mind.cognition, "vault", None) is not None
        and getattr(mind.cognition, "tools", None) is not None,
        "app.build() подключил CognitiveEngine со всеми Wave-2 и глубокими модулями и mc_planner",
    )
    check(store.val("SELECT COUNT(*) FROM diary WHERE instance_id=? AND kind='episode'", iid) >= 1,
          "Life.diary() выполнил ночную консолидацию (diary kind='episode')")

    # GlobalWorkspace и Beliefs вставляются после LIFE и до Ситуация; показанные bg-мысли -> shared=2
    mind.sim.availability = free
    bg_tid = store.run(
        "INSERT INTO thoughts(instance_id, conv_id, kind, trigger, text, salience, shared, ts) VALUES(?,?,?,?,?,?,0,?)",
        iid, None, "bg", "tick", "Думаю завтра проверить фотоловушку на просеке", 0.85, clock.time() - 300,
    )
    mind.cognition.workspace.put(iid, "thought", f"bg:{bg_tid}", "проверить фотоловушку на просеке", 0.85, now=clock.time())
    mind.cognition.beliefs.add_or_reinforce(iid, "social", "Короткие тёплые ответы вечером заходят лучше", 0.8, now=clock.time())
    llm.queue.append({
        "thought": "поделюсь идеей про шахматы",
        "decision": "reply",
        "messages": [{"text": "сыграем вечером в шахматы?"}],
        "confidence": 0.85,
        "uncertainty": "не знаю, свободен ли он",
        "expectation": "он обрадуется и согласится сыграть",
        "actions": [{"type": "goal", "op": "add", "title": "Дособрать корпус датчика", "domain": "project"}],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "ну как ты там?"))
    await settle(mind, clock)
    sp_cog = chat_calls()[-1][1][0]["content"]
    i_life = sp_cog.find("Твоя жизнь сейчас:")
    i_ws = sp_cog.find("ВНУТРЕННИЙ ФОКУС")
    i_bel = sp_cog.find("Твои усвоенные уроки")
    i_sit = sp_cog.find("Ситуация:")
    check(0 <= i_life < i_ws < i_bel < i_sit,
          "GlobalWorkspace и Beliefs стоят строго после LIFE и до Ситуация")
    check(store.val("SELECT shared FROM thoughts WHERE id=?", bg_tid) == 2,
          "показанная в рабочей памяти фоновая мысль отмечена shared=2 после отправки")
    check(store.val("SELECT COUNT(*) FROM goals WHERE instance_id=? AND title='Дособрать корпус датчика'", iid) == 1,
          "Mind.act() обработал действие goal (add)")
    check(store.val("SELECT COUNT(*) FROM thoughts WHERE instance_id=? AND kind='dialogue' AND expectation!=''", iid) >= 1,
          "Mind.think() записал метакогнитивную мысль диалога и ожидание")

    # Пост-debounce оценка исхода хода (ожидание «обрадуется» vs отказ -> prediction_error) + TheoryOfMind
    err_before = store.val("SELECT COUNT(*) FROM prediction_errors WHERE instance_id=?", iid)
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "ладно, отдыхай"}],
        "actions": [
            {"type": "learn", "topic": "ПИД-регулятор", "domain": "tech",
             "summary": "Контур обратной связи по ошибке", "gap": "настройка D"},
            {"type": "hypothesis", "domain": "tech",
             "statement": "Большой коэффициент D в ПИД-регуляторе усиливает шум датчика",
             "prediction": "выход начнёт дрожать при помехах"},
        ],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "нет, не хочу сегодня, я ужасно устал"))
    await settle(mind, clock)
    uid_dm = store.val("SELECT user_id FROM convs WHERE id=?", cid)
    tom_after = mind.cognition.tom.get(iid, uid_dm, now=clock.time())
    check(store.val("SELECT COUNT(*) FROM prediction_errors WHERE instance_id=?", iid) > err_before,
          "Mind.reply() оценил исход после debounce и зафиксировал prediction_error")
    check(tom_after["inferred_mood"] == "tired" and tom_after["mood_confidence"] >= 0.55,
          f"Mind.reply() обновил TheoryOfMind (mood={tom_after['inferred_mood']})")
    check(
        store.val("SELECT COUNT(*) FROM concepts WHERE instance_id=? AND name='ПИД-регулятор'", iid) == 1
        and store.val("SELECT COUNT(*) FROM hypotheses WHERE instance_id=? AND status='open'", iid) >= 1,
        "Mind.act() обработал действия learn и hypothesis",
    )

    # Поправка понятия через действие learn с correction + инъекция Learning/ToM/Reasoning/Skills в system_prompt
    mind.cognition.skills.register(
        iid, "tech", "Настройка ПИД-регулятора", "как настроить ПИД-регулятор и коэффициенты",
        steps=["поднять P", "добавить I", "аккуратно добавить D"], success=True, now=clock.time(),
    )
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "поняла, учту про D"}],
        "actions": [{
            "type": "learn", "topic": "ПИД-регулятор",
            "misconception": "D можно задирать без фильтра",
            "correction": "Для D нужен фильтр шума датчика",
        }],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "как настроить ПИД-регулятор, расскажи"))
    await settle(mind, clock)
    sp_sk = chat_calls()[-1][1][0]["content"]
    i_life2 = sp_sk.find("Твоя жизнь сейчас:")
    i_learn = sp_sk.find("ЧТО ТЫ ЗНАЕШЬ ПО ТЕМЕ")
    i_tom = sp_sk.find("ЧУВСТВО СОБЕСЕДНИКА")
    i_reas = sp_sk.find("ГИПОТЕЗЫ И АНАЛОГИИ")
    i_sk = sp_sk.find("ПРОВЕРЕННЫЕ ПРИЁМЫ")
    i_sit2 = sp_sk.find("Ситуация:")
    check(
        all(0 <= i_life2 < pos < i_sit2 for pos in (i_learn, i_tom, i_reas, i_sk))
        and (mind.last_route.get(cid) or {}).get("mode") == "technical",
        f"DynamicContextRouter (mode={(mind.last_route.get(cid) or {}).get('mode')}): Learning, ToM, Reasoning и Skills стоят строго после LIFE и до Ситуация",
    )
    pid_row = store.one("SELECT lapses, summary FROM concepts WHERE instance_id=? AND name='ПИД-регулятор'", iid)
    check(pid_row and pid_row["lapses"] >= 1 and "фильтр шума" in pid_row["summary"],
          "Mind.act() learn с correction вызвал record_correction (lapse + новое понимание)")

    # Новые админ-команды: /mind, /goals, /beliefs, /think, /recall, /model, /diary, /learn, /skills, /tom, /hypotheses
    cmds_to_run = (
        "/mind", "/goals add Новая цель из чата", "/goals", "/beliefs", "/think",
        "/recall фотоловушка", "/model", "/diary",
        "/learn", "/learn Радиоволны", "/skills", "/tom", "/hypotheses",
    )
    for cmd_txt in cmds_to_run:
        await mind.on_incoming(msg("telegram", "111", "111", cmd_txt))
        await settle(mind, clock, 1)
    cmd_outs = [t for _, t, _ in tg.sent[-len(cmds_to_run):]]
    check("Разум:" in cmd_outs[0] and "учёба и навыки:" in cmd_outs[0]
          and "добавлена" in cmd_outs[1] and "Новая цель из чата" in cmd_outs[2]
          and "Короткие тёплые ответы" in cmd_outs[3] and "💭" in cmd_outs[4]
          and "Поиск" in cmd_outs[5] and "embed:" in cmd_outs[6] and "· итог" in cmd_outs[7],
          f"админ-команды /mind, /goals, /beliefs, /think, /recall, /model и /diary работают ({[s[:20] for s in cmd_outs[:8]]})")
    check("Понятий:" in cmd_outs[8] and "ПИД-регулятор" in cmd_outs[8]
          and "Учёба" in cmd_outs[9] and "Радиоволны" in cmd_outs[9]
          and "Навыки" in cmd_outs[10] and "Настройка ПИД-регулятора" in cmd_outs[10]
          and "Модель собеседника" in cmd_outs[11] and "настрой:" in cmd_outs[11]
          and "Гипотезы" in cmd_outs[12] and "коэффициент D" in cmd_outs[12],
          f"админ-команды /learn, /learn <тема>, /skills, /tom, /hypotheses работают ({[s[:22] for s in cmd_outs[8:]]})")

    # 14б. Wave 3 интеграция: DynamicContextRouter, AffectiveMemory, SocialGraph, calc/fact_check/creative actions и новые команды
    # 1) AffectiveMemory somatic reaction в Mind.reply() + инъекция в system_prompt
    mind.cognition.affect.tag(
        iid, "topic", "паяльник", label="паяльник", valence=0.85, arousal=0.60,
        note="успокаивает и радует", now=clock.time(),
    )
    mood_v_before = float(mind.sim.get(iid)["mood"]["v"])
    llm.queue.append({"decision": "reply", "messages": [{"text": "обожаю возиться с паяльником"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "как там твой паяльник поживает?"))
    await settle(mind, clock)
    mood_v_after = float(mind.sim.get(iid)["mood"]["v"])
    sp_aff = chat_calls()[-1][1][0]["content"]
    check(
        mood_v_after > mood_v_before
        and bool(mind._last_affect.get(cid))
        and "ЭМОЦИОНАЛЬНЫЙ ОТКЛИК" in sp_aff
        and sp_aff.find("Твоя жизнь сейчас:") < sp_aff.find("ЭМОЦИОНАЛЬНЫЙ ОТКЛИК") < sp_aff.find("Ситуация:"),
        f"Mind.reply() вызвал AffectiveMemory.react_to_text (v: {mood_v_before:.3f}->{mood_v_after:.3f}) и вставил отклик после LIFE",
    )

    # 2) DynamicContextRouter режимы: casual (экономит токены), emotional (+counterfactual), group (+social, без tom)
    store.run("UPDATE mental_models SET inferred_mood='neutral', mood_confidence=0.1 WHERE instance_id=?", iid)
    llm.queue.append({"decision": "reply", "messages": [{"text": "норм, сижу у окна"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "привет, как дела?"))
    await settle(mind, clock)
    route_casual = mind.last_route.get(cid) or {}
    check(
        route_casual.get("mode") == "casual" and route_casual.get("chars", 9999) <= 900
        and "learning" not in (route_casual.get("included") or [])
        and "skills" not in (route_casual.get("included") or []),
        f"DynamicContextRouter: casual режим экономит бюджет ({route_casual})",
    )

    llm.queue.append({"decision": "reply", "messages": [{"text": "я рядом, не торопись"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "мне так грустно и тревожно сегодня, плохо мне"))
    await settle(mind, clock)
    route_emo = mind.last_route.get(cid) or {}
    sp_emo = chat_calls()[-1][1][0]["content"]
    check(
        route_emo.get("mode") == "emotional"
        and "МЫСЛЕННАЯ ПРОВЕРКА" in sp_emo
        and sp_emo.find("Твоя жизнь сейчас:") < sp_emo.find("МЫСЛЕННАЯ ПРОВЕРКА") < sp_emo.find("Ситуация:"),
        f"DynamicContextRouter: emotional режим включает детерминированный Counterfactual ({route_emo.get('included')})",
    )

    # 3) SocialGraph в групповом чате + маршрутизация group (social есть, tom нет)
    llm.queue.append({"decision": "reply", "messages": [{"text": "ого, круто разбираетесь"}]})
    await mind.on_incoming(msg("discord", "chan1", "222", "резистор на 10 ком и транзистор спасут схему питания, советую проверить",
                               kind="group", name="Алекс", title="#общий", server="Клуб", mentions_bot=False))
    await settle(mind, clock, 2)
    await mind.on_incoming(msg("discord", "chan1", "333", "ахах спасибо Алекс, транзистор реально выручил! пур, что думаешь?",
                               kind="group", name="Петя", title="#общий", server="Клуб", mentions_bot=True))
    await settle(mind, clock)
    gcid = store.val("SELECT id FROM convs WHERE kind='group'")
    sg_snap = mind.cognition.social.snapshot(iid, conv_id=gcid)
    route_grp = mind.last_route.get(gcid) or {}
    sp_grp = chat_calls()[-1][1][0]["content"]
    check(
        len(sg_snap["edges"]) >= 1
        and len(sg_snap["profiles"]) >= 1
        and route_grp.get("mode") == "group"
        and "КОНТЕКСТ ГРУППЫ" in sp_grp
        and "ЧУВСТВО СОБЕСЕДНИКА" not in sp_grp,
        f"SocialGraph обновил связи/профиль группы и DynamicContextRouter (group) вставил КОНТЕКСТ ГРУППЫ без ToM",
    )

    # 4) Dialogue Actions: calc (SafeSandbox + epistemic + SANDBOX_DONE), fact_check (async), creative (start + step)
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "щас посчитаю"}],
        "actions": [{"type": "calc", "code": "sum(x*x for x in range(1, 6))"}],
    })
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "ровно 55 получается!"}],
        "actions": [{"type": "calc", "code": "1+1"}],  # рекурсивный calc должен быть вырезан
    })
    calc_calls_before = len(chat_calls())
    await mind.on_incoming(msg("telegram", "111", "111", "посчитай сумму квадратов от 1 до 5"))
    await settle(mind, clock)
    calc_calls_after = chat_calls()[calc_calls_before:]
    sb_claim = store.one(
        "SELECT * FROM epistemic_claims WHERE instance_id=? AND source_kind='sandbox_calc' ORDER BY id DESC LIMIT 1",
        iid,
    )
    check(
        len(calc_calls_after) == 2
        and "55" in calc_calls_after[1][1][0]["content"]
        and sb_claim is not None and sb_claim["status"] == "verified" and sb_claim["reliability"] >= 0.94
        and "55" in said()[0],
        "Mind.act() выполнил calc через SafeSandbox, записал verified epistemic_claim и провёл follow-up без рекурсии",
    )

    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "проверю этот факт и начну заметку про антенны"}],
        "actions": [
            {"type": "fact_check", "claim": "Вода кипит при 100 градусах при нормальном давлении"},
            {"type": "creative", "op": "start", "title": "Заметки про антенны", "kind": "note"},
            {"type": "creative", "op": "step", "title": "Заметки про антенны"},
        ],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "проверь факт про кипение воды и запиши идею про антенны"))
    await settle(mind, clock)
    fc_row = store.one(
        "SELECT * FROM epistemic_claims WHERE instance_id=? AND claim LIKE '%кипит%' ORDER BY id DESC LIMIT 1",
        iid,
    )
    cr_row = store.one(
        "SELECT * FROM creative_projects WHERE instance_id=? AND title='Заметки про антенны'",
        iid,
    )
    check(
        fc_row is not None and fc_row["status"] == "verified"
        and cr_row is not None and bool(cr_row["artifact"]),
        "Mind.act() обработал fact_check (async) и creative (start + step)",
    )

    # Спорное утверждение для проверки подсветки в /claims
    store.run("INSERT INTO facts(instance_id, about, text, kind, importance, ts) VALUES(?,?,?,?,?,?)",
              iid, uid_dm, "У него рыжий кот", "fact", 3, clock.time())
    mind.cognition.epistemic.record_claim(iid, "У него никогда не было рыжего кота", source_kind="user_claim", now=clock.time())
    mind.cognition.narrative.touch_interest(iid, "Радиоастрономия", delta=0.25, origin="chat", now=clock.time())

    # Новые админ-команды: /calc (успех и блок побега), /chapters, /projects, /claims, /social, /diag
    adv_cmds = (
        "/calc 2 ** 10 + 24",
        "/calc import os",
        "/chapters",
        "/projects",
        "/claims",
        "/social",
        "/diag",
        "/mind",
    )
    for cmd_txt in adv_cmds:
        await mind.on_incoming(msg("telegram", "111", "111", cmd_txt))
        await settle(mind, clock, 1)
    adv_outs = [t for _, t, _ in tg.sent[-len(adv_cmds):]]
    check(
        "1048" in adv_outs[0]
        and "Ошибка" in adv_outs[1]
        and ("Главы жизни" in adv_outs[2] and "Радиоастрономия" in adv_outs[2])
        and ("Творческие проекты" in adv_outs[3] and "Заметки про антенны" in adv_outs[3])
        and ("Утверждения" in adv_outs[4] and "disputed" in adv_outs[4] and "конфликт:" in adv_outs[4])
        and ("Социальный граф" in adv_outs[5] and "Алекс" in adv_outs[5])
        and ("Диагностика" in adv_outs[6] and "budget_scale" in adv_outs[6])
        and "расширенная когниция:" in adv_outs[7]
        and "глубокая когниция:" in adv_outs[7],
        f"новые админ-команды /calc, /chapters, /projects, /claims, /social, /diag и обновлённый /mind работают",
    )

    # 14в. Deep Cognition (Wave 3): System 2, prompt cues, EventBus, actions, senses docs, deep commands
    import shutil
    import tempfile
    import zlib

    # 1) System 2: пропускает бытовой casual-чат и включается на сложном вопросе (после LIFE и до Ситуация)
    store.run("UPDATE mental_models SET inferred_mood='neutral', mood_confidence=0.1 WHERE instance_id=?", iid)
    clock.advance(120)
    s2_before_casual = llm.s2_calls
    llm.queue.append({"decision": "reply", "messages": [{"text": "ага, всё спокойно"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "привет, как ты?"))
    await settle(mind, clock)
    sp_cas2 = chat_calls()[-1][1][0]["content"]
    check(
        llm.s2_calls == s2_before_casual and "ВНУТРЕННИЙ РАЗБОР (System 2)" not in sp_cas2,
        "System 2 не делает лишних smart-вызовов на обычном бытовом чате",
    )

    # Добавляем проспективную дату (на сегодня) и калибровку стиля, чтобы проверить инъекцию подсказок в system_prompt
    loc_now = clock.local(clock.time())
    mind.cognition.prospective.upsert(
        iid,
        "День первой сборки платы",
        kind="anniversary",
        schedule={"month": loc_now.month, "day": loc_now.day, "hour": loc_now.hour, "minute": 0},
        confidence=0.95,
        source="admin",
        now=clock.time(),
    )
    await mind.cognition.calibration.calibrate(iid, mind=mind, now=clock.time(), force=True)
    clock.advance(120)
    s2_before_deep = llm.s2_calls
    llm.queue.append({"decision": "reply", "messages": [{"text": "сейчас разложу по полочкам плюсы и минусы"}]})
    await mind.on_incoming(msg(
        "telegram", "111", "111",
        "объясни, почему транзистор в ключевом режиме греется меньше и в чём плюсы и минусы ШИМ?",
    ))
    await settle(mind, clock)
    sp_deep = chat_calls()[-1][1][0]["content"]
    i_life_d = sp_deep.find("Твоя жизнь сейчас:")
    i_s2_d = sp_deep.find("ВНУТРЕННИЙ РАЗБОР (System 2)")
    i_prosp_d = sp_deep.find("РИТМЫ И ДАТЫ:")
    i_cal_d = sp_deep.find("КАЛИБРОВКА СТИЛЯ")
    i_tools_d = sp_deep.find("ДОСТУПНЫЕ ИНСТРУМЕНТЫ:")
    i_sit_d = sp_deep.find("Ситуация:")
    check(
        llm.s2_calls == s2_before_deep + 1
        and all(0 <= i_life_d < pos < i_sit_d for pos in (i_s2_d, i_prosp_d, i_cal_d, i_tools_d)),
        f"System 2, Prospective, StyleCalibration и ToolRegistry вставляются строго после LIFE и до Ситуация",
    )

    # 2) Dialogue Actions: research, ingest (URL), tool (remind), learn(correction) -> EventBus цепочка!
    async def fake_url_fetch(url):
        html = (
            "<html><head><title>Радиосправочник</title></head>"
            "<body><h1>Сверхрегенератор</h1><p>Сверхрегенеративный приёмник работает с периодическим срывом генерации.</p></body></html>"
        )
        return html.encode("utf-8"), "text/html", url

    mind.cognition.ingestion.fetcher = fake_url_fetch
    b_corr_id = mind.cognition.beliefs.add_or_reinforce(
        iid, "tech", "Сверхрегенератор работает полностью без обратной связи", confidence=0.82, now=clock.time(),
    )
    b_conf_before = store.val("SELECT confidence FROM beliefs WHERE id=?", b_corr_id)
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "исследую тему, изучу ссылку, поставлю напоминание и поправлю себя"}],
        "actions": [
            {"type": "research", "topic": "Сверхрегенеративный приёмник"},
            {"type": "ingest", "url": "https://example.org/radio-guide"},
            {"type": "tool", "name": "remind", "args": {"title": "Проверить антенну на крыше", "in_hours": 3}},
            {
                "type": "learn",
                "topic": "Сверхрегенератор",
                "domain": "tech",
                "misconception": "Сверхрегенератор работает полностью без обратной связи",
                "correction": "Сверхрегенератор использует положительную обратную связь со срывом колебаний",
            },
        ],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "помоги разобраться со сверхрегенератором и ссылкой"))
    await settle(mind, clock)
    res_row = store.one(
        "SELECT * FROM research_sessions WHERE instance_id=? AND topic='Сверхрегенеративный приёмник' ORDER BY id DESC LIMIT 1",
        iid,
    )
    doc_url_row = store.one(
        "SELECT * FROM ingested_docs WHERE instance_id=? AND source_ref='https://example.org/radio-guide'",
        iid,
    )
    rem_row = store.one(
        "SELECT * FROM prospective_items WHERE instance_id=? AND kind='reminder' AND title='Проверить антенну на крыше'",
        iid,
    )
    b_conf_after = store.val("SELECT confidence FROM beliefs WHERE id=?", b_corr_id)
    b_err_after = store.val("SELECT errors FROM beliefs WHERE id=?", b_corr_id)
    eb_types = {e["event_type"] for e in mind.cognition.event_bus.recent(iid, limit=30)}
    check(
        res_row is not None and res_row["status"] == "done"
        and doc_url_row is not None
        and rem_row is not None
        and b_conf_after < b_conf_before and b_err_after >= 1
        and {"research_done", "doc_ingested", "tool_called", "concept_corrected"}.issubset(eb_types)
        and store.val("SELECT COUNT(*) FROM epistemic_claims WHERE instance_id=? AND source_kind='user_claim' AND claim LIKE '%Сверхрегенератор%'", iid) >= 1
        and store.val("SELECT COUNT(*) FROM hypotheses WHERE instance_id=? AND statement LIKE '%Сверхрегенератор%'", iid) >= 1
        and store.val("SELECT COUNT(*) FROM affective_tags WHERE instance_id=? AND target_key='сверхрегенератор'", iid) >= 1,
        f"Mind.act() выполнил research/ingest/tool/learn и запустил кросс-модульные цепочки EventBus ({sorted(eb_types)})",
    )

    # 3) Senses.py: извлечение текста из .md и .pdf + авто-усвоение в Mind.sense()
    def _make_mini_pdf(text_line: str) -> bytes:
        stream = zlib.compress(f"BT /F1 12 Tf 72 720 Td ({text_line}) Tj ET".encode("utf-8"))
        return (
            b"%PDF-1.4\n1 0 obj << /Length " + str(len(stream)).encode("ascii")
            + b" /Filter /FlateDecode >>\nstream\n" + stream + b"\nendstream\nendobj\n%%EOF\n"
        )

    doc_files = {
        "DOC_MD": "# Фильтр Баттерворта\nПлоская АЧХ в полосе пропускания без пульсаций.".encode("utf-8"),
        "DOC_PDF": _make_mini_pdf("Oscilloscope calibration manual for low-noise probes"),
    }

    async def _fake_dl(ref):
        return doc_files[ref]

    tg.download = _fake_dl
    m_md = msg("telegram", "111", "111", "глянь файл")
    m_md.media = ["файл filter.md"]
    m_md.attachments = [{"kind": "document", "label": "файл filter.md", "name": "filter.md", "ref": "DOC_MD", "mime": "text/markdown"}]
    llm.queue.append({"decision": "reply", "messages": [{"text": "почитала заметку про фильтр"}]})
    await mind.on_incoming(m_md)
    await settle(mind, clock)
    md_msg = store.val("SELECT content FROM messages WHERE conv_id=? AND role='user' ORDER BY id DESC LIMIT 1", cid)

    m_pdf = msg("telegram", "111", "111", "")
    m_pdf.media = ["файл probe.pdf"]
    m_pdf.attachments = [{"kind": "document", "label": "файл probe.pdf", "name": "probe.pdf", "ref": "DOC_PDF", "mime": "application/pdf"}]
    llm.queue.append({"decision": "reply", "messages": [{"text": "ух ты, инструкция к осциллографу"}]})
    await mind.on_incoming(m_pdf)
    await settle(mind, clock)
    pdf_msg = store.val("SELECT content FROM messages WHERE conv_id=? AND role='user' ORDER BY id DESC LIMIT 1", cid)
    check(
        "[файл filter.md:" in md_msg and "Баттерворта" in md_msg
        and "[файл probe.pdf:" in pdf_msg and "Oscilloscope" in pdf_msg
        and store.val("SELECT COUNT(*) FROM ingested_docs WHERE instance_id=? AND source_ref='filter.md'", iid) == 1
        and store.val("SELECT COUNT(*) FROM ingested_docs WHERE instance_id=? AND source_ref='probe.pdf'", iid) == 1,
        "Senses.py извлёк текст из .md и .pdf в [файл <name>: ...], а Mind.sense() авто-усвоил их в ingested_docs",
    )

    # 4) Новые глубокие админ-команды: /research, /ingest, /calendar, /style, /vault, /tools, /bus
    tmp_vault = Path(tempfile.mkdtemp(prefix="pur_test_vault_"))
    old_vdir = mind.cognition.vault.vault_dir
    mind.cognition.vault.vault_dir = tmp_vault
    try:
        deep_cmds = (
            "/research Ламповый усилитель",
            "/ingest Конспект по конденсаторам: керамика фильтрует ВЧ, электролиты держат питание.",
            "/calendar add 15.11 День первого запуска",
            "/calendar",
            "/style calibrate",
            "/style",
            "/style rollback",
            "/vault export",
            "/vault sync",
            "/tools",
            "/tools off rss_fetch",
            "/tools on rss_fetch",
            "/bus",
        )
        for cmd_txt in deep_cmds:
            await mind.on_incoming(msg("telegram", "111", "111", cmd_txt))
            await settle(mind, clock, 1)
        deep_outs = [t for _, t, _ in tg.sent[-len(deep_cmds):]]
        check(
            "Исследование" in deep_outs[0] and "Ламповый усилитель" in deep_outs[0]
            and "Усвоено" in deep_outs[1]
            and "Добавлено" in deep_outs[2]
            and "День первого запуска" in deep_outs[3]
            and "Калибровка стиля" in deep_outs[4]
            and "Стиль общения" in deep_outs[5]
            and "Откат стиля" in deep_outs[6]
            and "Vault export" in deep_outs[7]
            and "Vault sync" in deep_outs[8]
            and "Инструменты" in deep_outs[9] and "calc" in deep_outs[9]
            and "rss_fetch: выкл" in deep_outs[10]
            and "rss_fetch: вкл" in deep_outs[11]
            and "Шина событий" in deep_outs[12],
            "все глубокие админ-команды (/research, /ingest, /calendar, /style, /vault, /tools, /bus) работают",
        )
    finally:
        mind.cognition.vault.vault_dir = old_vdir
        shutil.rmtree(tmp_vault, ignore_errors=True)

    # 14г. Desktop Vision + Benchmark wiring (privacy-first default OFF, screen action, /screen, /bench)
    import pur.benchmark as _bench_mod
    from pur.cognition.contracts import (
        AGI_TOGGLES,
        MIND_CONFIG_BOUNDS,
        clamp_mind_config,
        get_mind_config,
        is_agi_enabled,
    )
    from pur.desktop import DesktopVision, encode_rgb_png

    check(
        isinstance(mind.desktop, DesktopVision)
        and mind.desktop.is_enabled() is False
        and mind.desktop.workspace is mind.cognition.workspace,
        "app.build() подключил mind.desktop (DesktopVision) с privacy-first default is_enabled()==False",
    )
    check(
        "agi.desktop_vision" in AGI_TOGGLES
        and is_agi_enabled(store, "agi.desktop_vision") is False
        and is_agi_enabled(store, "agi.bg_thoughts") is True
        and is_agi_enabled(store, "agi.system2") is True
        and MIND_CONFIG_BOUNDS.get("agi.desktop_auto_sec") == (0, 600)
        and clamp_mind_config("agi.desktop_auto_sec", 999) == 600
        and get_mind_config(store).get("agi.desktop_auto_sec") == 0,
        "contracts: agi.desktop_vision по умолчанию False (остальные тумблеры не сломаны), agi.desktop_auto_sec в (0, 600)",
    )
    store.set_setting("agi.desktop_vision", "1")
    flipped_on = is_agi_enabled(store, "agi.desktop_vision") and mind.desktop.is_enabled()
    store.set_setting("agi.desktop_vision", None)
    flipped_off = (not is_agi_enabled(store, "agi.desktop_vision")) and (not mind.desktop.is_enabled())
    check(flipped_on and flipped_off, "is_agi_enabled(store, 'agi.desktop_vision') переключается на True при '1' и обратно на False")

    # Подменяем capture_fn / window_fn без реального Win32 GDI
    desk_captures = []
    desk_win = {"title": "main.py — PUR — Visual Studio Code", "process": "Code.exe", "pid": 4242, "supported": True}
    desk_png = encode_rgb_png(4, 4, bytes(4 * 4 * 3))

    def _fake_desk_capture(max_width=1280, window_only=False):
        desk_captures.append((max_width, window_only))
        return desk_png

    def _fake_desk_window():
        return dict(desk_win)

    mind.desktop._capture_fn = _fake_desk_capture
    mind.desktop._window_fn = _fake_desk_window
    mind.desktop._custom_capture = True

    def vision_calls():
        return [c for c in llm.calls if c[0] == "vision"]

    # 1) screen-действие при ВЫКЛ зрении: пропускается без захвата, vision LLM и follow-up
    c_before, v_before, cap_before = len(chat_calls()), len(vision_calls()), len(desk_captures)
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "увы, доступ к обзору пока выключен"}],
        "actions": [{"type": "screen", "question": "что в коде?"}],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "посмотри на мой экран"))
    await settle(mind, clock)
    check(
        len(desk_captures) == cap_before
        and len(vision_calls()) == v_before
        and len(chat_calls()) == c_before + 1,
        "Mind.act(): действие screen при выключенном зрении пропускается (0 захватов, 0 vision, без follow-up)",
    )

    # 2) Life.tick() под FakeClock никогда не запускает desktop.auto_tick даже при включённом авто-интервале
    store.set_setting("agi.desktop_vision", "1")
    store.set_setting("desktop.auto_sec", "30")
    cap_before, v_before = len(desk_captures), len(vision_calls())
    clock.advance(120)
    await life.tick()
    await settle(mind, clock, 1)
    store.set_setting("desktop.auto_sec", None)
    store.set_setting("agi.desktop_vision", "0")
    check(
        len(desk_captures) == cap_before and len(vision_calls()) == v_before,
        "Life.tick(): под FakeClock никогда не захватывает экран (0 захватов, 0 vision)",
    )

    # 3) /screen on -> screen-действие выполняет inspect + follow-up (без рекурсии) + prompt_block после LIFE и до Ситуация
    await mind.on_incoming(msg("telegram", "111", "111", "/screen on"))
    await settle(mind, clock, 1)
    scr_on_out = tg.sent[-1][1]
    check(
        "ВКЛ" in scr_on_out and store.setting("agi.desktop_vision") == "1" and mind.desktop.is_enabled(),
        f"/screen on включает agi.desktop_vision ({scr_on_out[:60]})",
    )

    c_before, v_before, cap_before = len(chat_calls()), len(vision_calls()), len(desk_captures)
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "минутку, погляжу в редактор"}],
        "actions": [{"type": "screen", "question": "что открыто в редакторе?"}],
    })
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "вижу VS Code с main.py и тестами!"}],
        "actions": [{"type": "screen", "question": "ещё раз"}],  # рекурсивный screen должен быть вырезан
    })
    await mind.on_incoming(msg("telegram", "111", "111", "глянь, что у меня в VS Code открыто"))
    await settle(mind, clock)
    scr_chats = chat_calls()[c_before:]
    check(
        len(desk_captures) == cap_before + 1
        and len(vision_calls()) == v_before + 1
        and len(scr_chats) == 2
        and "Ты только что взглянула на экран пользователя" in scr_chats[1][1][0]["content"]
        and "Code.exe" in scr_chats[1][1][0]["content"]
        and "main.py" in said()[0],
        "Mind.act(): действие screen при ВКЛ делает снимок, вызывает vision и follow-up без рекурсии",
    )

    # Свежий prompt_block в system_prompt строго после LIFE и до Ситуация
    llm.queue.append({"decision": "reply", "messages": [{"text": "да, всё понятно"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "ага, спасибо"))
    await settle(mind, clock)
    sp_desk = chat_calls()[-1][1][0]["content"]
    i_life_scr = sp_desk.find("Твоя жизнь сейчас:")
    i_desk_scr = sp_desk.find("НА ЭКРАНЕ ПОЛЬЗОВАТЕЛЯ")
    i_sit_scr = sp_desk.find("Ситуация:")
    check(
        0 <= i_life_scr < i_desk_scr < i_sit_scr and "VS Code" in sp_desk,
        "Mind.system_prompt(): вставляет свежий блок DesktopVision строго после LIFE и до Ситуация",
    )

    # 4) Приватное окно при ВКЛ зрении: действие screen блокируется чисто без утечки и follow-up
    desk_win.update({"title": "1Password — Personal Vault", "process": "1Password.exe"})
    c_before, v_before, cap_before = len(chat_calls()), len(vision_calls()), len(desk_captures)
    llm.queue.append({
        "decision": "reply",
        "messages": [{"text": "попробую глянуть"}],
        "actions": [{"type": "screen", "question": "что там?"}],
    })
    await mind.on_incoming(msg("telegram", "111", "111", "посмотри это окно"))
    await settle(mind, clock)
    check(
        len(desk_captures) == cap_before
        and len(vision_calls()) == v_before
        and len(chat_calls()) == c_before + 1
        and "Personal Vault" not in tg.sent[-1][1],
        "Mind.act(): приватное окно блокируется чисто без захвата, follow-up и утечки заголовка",
    )

    # 5) Админ-команды /screen status | <вопрос> (приватный и обычный) | off и /bench | /benchmark
    await mind.on_incoming(msg("telegram", "111", "111", "/screen status"))
    await settle(mind, clock, 1)
    scr_st_out = tg.sent[-1][1]

    cap_before = len(desk_captures)
    await mind.on_incoming(msg("telegram", "111", "111", "/screen что в окне паролей?"))
    await settle(mind, clock, 1)
    scr_priv_out = tg.sent[-1][1]
    priv_no_cap = len(desk_captures) == cap_before

    desk_win.update({"title": "main.py — PUR — Visual Studio Code", "process": "Code.exe"})
    clock.advance(20)
    cap_before = len(desk_captures)
    await mind.on_incoming(msg("telegram", "111", "111", "/screen какая ошибка в main.py?"))
    await settle(mind, clock, 1)
    scr_q_out = tg.sent[-1][1]
    q_did_cap = len(desk_captures) == cap_before + 1

    await mind.on_incoming(msg("telegram", "111", "111", "/screen off"))
    await settle(mind, clock, 1)
    scr_off_out = tg.sent[-1][1]

    cap_before = len(desk_captures)
    await mind.on_incoming(msg("telegram", "111", "111", "/screen глянь сейчас"))
    await settle(mind, clock, 1)
    scr_q_off_out = tg.sent[-1][1]
    off_no_cap = len(desk_captures) == cap_before

    check(
        "Зрение рабочего стола: ВКЛ" in scr_st_out and "приватный блок-лист:" in scr_st_out
        and "приватное окно скрыто" in scr_priv_out and priv_no_cap
        and "Экран (" in scr_q_out and "VS Code" in scr_q_out and q_did_cap
        and "ВЫКЛ" in scr_off_out and store.setting("agi.desktop_vision") == "0" and not mind.desktop.is_enabled()
        and "выключено" in scr_q_off_out and off_no_cap,
        "команды /screen status, /screen <вопрос> (приватность и снимок) и /screen off работают корректно",
    )

    orig_list_reports = _bench_mod.list_saved_reports
    _bench_mod.list_saved_reports = lambda reports_dir=None, limit=10: [{
        "name": "benchmark-20261207-120000",
        "filename": "benchmark-20261207-120000.json",
        "created_at": "2026-12-07T12:00:00",
        "suite": "quick",
        "models": ["deepseek-v4-flash", "deepseek-v4-pro"],
        "judge_model": "gpt-6-sol",
        "top_model": "deepseek-v4-pro",
        "top_score": 91.5,
        "cancelled": False,
        "has_md": True,
        "path": "reports/benchmark-20261207-120000.json",
    }][:limit]
    try:
        await mind.on_incoming(msg("telegram", "111", "111", "/bench quick deepseek-v4-flash,gpt-6-sol"))
        await settle(mind, clock, 1)
        bench_out = tg.sent[-1][1]
        await mind.on_incoming(msg("telegram", "111", "111", "/benchmark"))
        await settle(mind, clock, 1)
        bench_alias_out = tg.sent[-1][1]
    finally:
        _bench_mod.list_saved_reports = orig_list_reports

    check(
        "Модели → Бенчмарк" in bench_out
        and "benchmark.py --suite quick --models deepseek-v4-flash,gpt-6-sol" in bench_out
        and "deepseek-v4-pro" in bench_out and "91.5/100" in bench_out
        and "Модели → Бенчмарк" in bench_alias_out
        and "deepseek-v4-pro" in bench_alias_out,
        "команды /bench и /benchmark показывают CLI-подсказку, путь в Пульт и сводку последних отчётов",
    )

    # 14д. Метка платформы в промпте + блокировка чата/событий Minecraft при mc.chat=0 и во сне
    from pur.platforms.minecraft import MinecraftPlatform

    # Одноплатформенный Telegram-чат не добавляет лишнюю метку [в Telegram], а смешанная история (TG+DC) добавляет метки
    llm.queue.append({"decision": "reply", "messages": [{"text": "вижу оба канала"}]})
    await mind.on_incoming(msg("discord", "D-dm", "222", "привет из дискорда"))
    await settle(mind, clock)
    mixed_msgs = chat_calls()[-1][1]
    has_tg_tag = any("[в Telegram]" in (m.get("content") or "") for m in mixed_msgs if m.get("role") == "user")
    has_dc_tag = any("[в Discord]" in (m.get("content") or "") for m in mixed_msgs if m.get("role") == "user")
    check(has_tg_tag and has_dc_tag, "Mind.think(): при межплатформенной истории добавляет метки [в Telegram] и [в Discord]")

    # Изолированный кейс для одноплатформенного Telegram (без [в Telegram])
    st_tg_only = Store(":memory:")
    cl_tg_only = FakeClock(datetime(2026, 11, 8, 12, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    tg_only = FakePlatform("telegram")
    llm_tg_only = FakeLLM()
    m_tg_only, _ = build({"telegram": tg_only}, clock=cl_tg_only, store=st_tg_only, llm=llm_tg_only, search=NoSearch(), rng=random.Random(1))
    llm_tg_only.queue.append({"decision": "reply", "messages": [{"text": "привет"}]})
    await m_tg_only.on_incoming(msg("telegram", "111", "111", "проверка тега"))
    await settle(m_tg_only, cl_tg_only)
    single_plat_msgs = [c for c in llm_tg_only.calls if c[0] == "chat"][-1][1]
    check(not any("[в Telegram]" in (x.get("content") or "") for x in single_plat_msgs),
          "Mind.think(): одноплатформенный Telegram-чат не добавляет лишний тег [в Telegram]")

    # MinecraftPlatform: mc.chat=0 + защита сна
    mc_p = MinecraftPlatform(port=0, autostart=False)
    mc_p.mind = mind
    mc_p.ws = type("FakeWS", (), {"closed": False})()
    mc_p.in_world = True
    mc_p.world_name = "TestWorld"
    mc_p.state = {"hp": 20, "pos": [1, 64, 1]}
    mc_msgs_before = store.val("SELECT COUNT(*) FROM messages WHERE platform='minecraft'")
    mc_evs_before = store.val("SELECT COUNT(*) FROM events WHERE source='minecraft'")

    store.set_setting("mc.chat", "0")
    check(
        mc_p.is_chat_enabled() is False
        and mc_p.is_active_play() is False
        and mc_p.can_deliver() is False
        and mc_p.prompt_block() == "",
        "MinecraftPlatform: при mc.chat='0' отключает is_active_play, can_deliver и prompt_block",
    )
    await mc_p._on_packet({"type": "chat", "player": "TestUser", "text": "привет в майне", "dm": True, "players_count": 1})
    await mc_p._on_event({"kind": "death", "bot": "Pur", "pos": [1, 64, 1]})
    check(
        store.val("SELECT COUNT(*) FROM messages WHERE platform='minecraft'") == mc_msgs_before
        and store.val("SELECT COUNT(*) FROM events WHERE source='minecraft'") == mc_evs_before,
        "MinecraftPlatform: при mc.chat='0' чат и события из Minecraft не попадают в разум",
    )

    # При mc.chat='1', но во сне (03:00), чат из Minecraft тоже отбрасывается
    store.set_setting("mc.chat", "1")
    prev_asleep = mind.asleep
    mind.asleep = lambda inst_id=None: True
    try:
        check(mc_p.is_active_play() is False, "MinecraftPlatform: во сне is_active_play() == False")
        await mc_p._on_packet({"type": "chat", "player": "TestUser", "text": "ночной тест в 3 ночи", "dm": True, "players_count": 1})
        check(
            store.val("SELECT COUNT(*) FROM messages WHERE platform='minecraft'") == mc_msgs_before,
            "MinecraftPlatform: во сне сообщения из Minecraft не попадают в очередь ответов",
        )
    finally:
        mind.asleep = prev_asleep

    # Команда /mc_chat off | status | on
    await mind.on_incoming(msg("telegram", "111", "111", "/mc_chat off"))
    await settle(mind, clock, 1)
    mc_off_txt = tg.sent[-1][1]
    st_after_off = store.setting("mc.chat")
    await mind.on_incoming(msg("telegram", "111", "111", "/mc_chat status"))
    await settle(mind, clock, 1)
    mc_st_txt = tg.sent[-1][1]
    await mind.on_incoming(msg("telegram", "111", "111", "/mc_chat on"))
    await settle(mind, clock, 1)
    mc_on_txt = tg.sent[-1][1]
    check(
        "выкл" in mc_off_txt and st_after_off == "0"
        and "выкл" in mc_st_txt
        and "вкл" in mc_on_txt and store.setting("mc.chat") == "1",
        f"команда /mc_chat [off|status|on] корректно переключает mc.chat ({mc_off_txt!r} | {mc_on_txt!r})",
    )
    store.set_setting("mc.chat", None)

    # 14е. Регрессии живого прогона: JSON_TAIL + JSON_REFORMAT (без role=assistant), нет фальшивого "открыл чат",
    # /calendar add <день недели> -> prompt, и fact_checked -> EventBus
    # 1) JSON-retry: 1-й вызов возвращает plain text, 2-й получает JSON_REFORMAT без черновика в role='assistant'
    st_j = Store(":memory:")
    cl_j = FakeClock(datetime(2026, 12, 7, 11, 0, tzinfo=ZoneInfo("Europe/Moscow")))
    tg_j = FakePlatform("telegram")
    raw_calls_j = []

    class _JsonRetryLLM(FakeLLM):
        def __init__(self):
            super().__init__()
            self._step = 0
        async def chat(self, role, messages, max_tokens=800, temperature=0.9, json_mode=False):
            if role == "chat":
                raw_calls_j.append(list(messages))
                self._step += 1
                if self._step == 1:
                    return '{"decision":"reply","messages":[{"text":"привет"}]}'
                if self._step == 2:
                    return "простой текст без json"
                return '{"decision":"reply","messages":[{"text":"починено в json"}]}'
            return await super().chat(role, messages, max_tokens=max_tokens, temperature=temperature, json_mode=json_mode)

    m_j, _ = build({"telegram": tg_j}, clock=cl_j, store=st_j, llm=_JsonRetryLLM(), search=NoSearch(), rng=random.Random(1))
    await m_j.on_incoming(msg("telegram", "111", "111", "первое сообщение"))
    await settle(m_j, cl_j)
    await m_j.on_incoming(msg("telegram", "111", "111", "второе сообщение"))
    await settle(m_j, cl_j)
    first_call_last_msg = raw_calls_j[1][-1]["content"]
    retry_call_msgs = raw_calls_j[2]
    check(
        len(raw_calls_j) == 3
        and "строго одним JSON-объектом" in first_call_last_msg
        and retry_call_msgs[-1]["role"] == "user"
        and "простой текст без json" not in [x["content"] for x in retry_call_msgs if x["role"] == "assistant"]
        and "НЕ был отправлен" in retry_call_msgs[-1]["content"]
        and tg_j.sent[-1][1] == "починено в json",
        "Mind.think(): многоходовой вызов добавляет JSON_TAIL, а JSON-retry использует JSON_REFORMAT без role='assistant'",
    )

    # 2) При неотвеченном сообщении пользователя перед репликой бота не вставляется "(собеседник открыл чат)"
    uid_j = m_j.ident.user_for("telegram", "111", "Алекс")
    cid_j = m_j.ident.dm_conv(uid_j)
    m_j.add_message(cid_j, "user", "неотвеченный вопрос", "telegram", "111", "u_unans", uid_j, "Алекс")
    m_j.add_message(cid_j, "assistant", "ответ на старое сообщение", "telegram", "111", "b_old")
    await m_j.think(cid_j, m_j.recent(cid_j))
    tail_msg_unans = raw_calls_j[-1][-1]["content"]
    check(
        "(собеседник открыл чат)" not in tail_msg_unans
        and "неотвеченное сообщение" in tail_msg_unans,
        "Mind.think(): при неотвеченном сообщении до реплики бота не подставляет '(собеседник открыл чат)'",
    )

    # 3) /calendar add суббота настроить антенну -> recurring_plan, попадает в render_prompt и system_prompt
    await mind.on_incoming(msg("telegram", "111", "111", "/calendar add суббота настроить антенну"))
    await settle(mind, clock, 1)
    cal_row = store.one("SELECT * FROM prospective_items WHERE instance_id=? AND norm_title='настроить антенну'", iid)
    prosp_txt = mind.cognition.prospective.render_prompt(iid, now=clock.time(), max_chars=260)
    llm.queue.append({"decision": "reply", "messages": [{"text": "поняла про субботу"}]})
    await mind.on_incoming(msg("telegram", "111", "111", "какие планы в субботу?"))
    await settle(mind, clock)
    sp_cal = chat_calls()[-1][1][0]["content"]
    check(
        cal_row is not None and cal_row["kind"] == "recurring_plan"
        and '"weekdays": [5]' in cal_row["schedule"]
        and "настроить антенну" in prosp_txt
        and "настроить антенну" in sp_cal,
        "/calendar add суббота ... создаёт recurring_plan и попадает в prospective.render_prompt и system_prompt",
    )

    # 4) _run_fact_check эмитит fact_checked в EventBus с непустым handled_by
    async def _fc_search(q):
        return "На Эвересте вода кипит при 69 градусах."
    mind.search.find = _fc_search
    llm.queue.append({"verdict": "refuted", "reliability": 0.05, "evidence": "На Эвересте 69 C"})
    await mind._run_fact_check(iid, "Вода на Эвересте кипит при 120 градусах", now=clock.time())
    fc_ev = [e for e in mind.cognition.event_bus.recent(iid, limit=10) if e["event_type"] == "fact_checked"]
    check(
        bool(fc_ev) and "engine.fact_checked" in (fc_ev[0].get("handled_by") or []),
        "Mind._run_fact_check() эмитит fact_checked в EventBus и обновляет workspace",
    )

    # 15. Audit: когнитивные проверки и инварианты обучения + расширенной когниции
    from pur.audit import Audit
    now_a = clock.time()
    tl_a = Audit(mind).timeline(iid, now_a)
    slp = next((x for x in tl_a if x[2] == "sleep"), None)
    if slp:
        store.run("INSERT INTO thoughts(instance_id, kind, trigger, text, salience, shared, ts) VALUES(?,?,?,?,?,?,?)",
                  iid, "bg", "tick", "Мысль посреди ночной зарядки", 0.5, 2, (slp[0] + slp[1]) / 2)
        store.run("INSERT INTO thoughts(instance_id, kind, trigger, text, salience, shared, ts) VALUES(?,?,?,?,?,?,?)",
                  iid, "study", "review", "Повторяла конспекты во сне", 0.58, 2, (slp[0] + slp[1]) / 2)
        store.run("INSERT INTO thoughts(instance_id, kind, trigger, text, salience, shared, ts) VALUES(?,?,?,?,?,?,?)",
                  iid, "creative", "tick", "Писала этюд посреди сна", 0.55, 2, (slp[0] + slp[1]) / 2)
        store.run(
            "INSERT INTO research_sessions(instance_id, topic, status, hops, created, updated) VALUES(?,?,?,?,?,?)",
            iid, "Исследование посреди ночного сна", "done", 1, (slp[0] + slp[1]) / 2, (slp[0] + slp[1]) / 2,
        )
    for k in range(5):
        store.run("INSERT INTO thoughts(instance_id, kind, trigger, text, salience, shared, ts) VALUES(?,?,?,?,?,?,?)",
                  iid, "bg", "tick", "Одинаковая навязчивая мысль про старый паяльник на столе", 0.5, 2, now_a - 300 + k * 20)
    store.run("INSERT INTO goals(instance_id, domain, title, status, created, updated) VALUES(?,?,?,?,?,?)",
              iid, "life", "Давно забытая цель", "active", now_a - 100 * 3600, now_a - 80 * 3600)
    store.run("INSERT INTO beliefs(instance_id, domain, rule, confidence, status, created, updated) VALUES(?,?,?,?,?,?,?)",
              iid, "general", "Битое правило с плохой уверенностью", 1.5, "active", now_a, now_a)
    bad_cid = store.run(
        "INSERT INTO concepts(instance_id, name, norm_name, domain, mastery, created, updated) VALUES(?,?,?,?,?,?,?)",
        iid, "Битое понятие", "битое понятие", "general", 1.8, now_a, now_a,
    )
    store.run(
        "INSERT INTO concept_links(instance_id, src_id, dst_id, relation, created) VALUES(?,?,?,?,?)",
        iid, bad_cid, bad_cid, "related", now_a,
    )
    store.run(
        "INSERT INTO skills(instance_id, domain, name, norm_name, mastery, created, updated) VALUES(?,?,?,?,?,?,?)",
        iid, "mc", "Битый навык", "битый навык", -0.2, now_a, now_a,
    )
    store.run(
        "INSERT INTO affective_tags(instance_id, target_type, target_key, label, valence, arousal, strength, hits, note, updated) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        iid, "topic", "битый_аффект", "битый аффект", 2.5, -0.3, 0.8, 1, "", now_a,
    )
    store.run(
        "INSERT INTO epistemic_claims(instance_id, claim, norm_claim, source_kind, reliability, status, created, updated) "
        "VALUES(?,?,?,?,?,?,?,?)",
        iid, "Битое утверждение", "битое утверждение", "guess", 1.4, "unverified", now_a, now_a,
    )
    store.run(
        "INSERT INTO diagnostics_log(instance_id, day, budget_scale, ts) VALUES(?,?,?,?)",
        iid, "2026-11-01", 0.05, now_a,
    )
    store.run(
        "INSERT INTO style_calibration(instance_id, version, params, metrics, changelog, active, created) VALUES(?,?,?,?,?,?,?)",
        iid, 99, json.dumps({"verbosity": 2.5, "curiosity_rate": 3.0}), "{}", "битая калибровка", 0, now_a,
    )
    store.run(
        "INSERT INTO prospective_items(instance_id, kind, title, norm_title, schedule, confidence, status, created, updated) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        iid, "rhythm", "Битый ритм", "битый ритм", "{}", 1.8, "active", now_a, now_a,
    )
    rep_a = Audit(mind).run(iid, since=now_a - 3 * 86400, until=now_a)
    a_rules = {f["rule"] for f in rep_a["findings"]}
    edu_errs = [f for f in rep_a["findings"] if f["rule"] == "обучение" and f["level"] == "ошибка"]
    adv_errs = [f for f in rep_a["findings"] if f["rule"] == "аффект и верификация" and f["level"] == "ошибка"]
    deep_errs = [f for f in rep_a["findings"] if f["rule"] == "калибровка и ритмы" and f["level"] == "ошибка"]
    check((not slp or ("мысли во сне" in a_rules and "учёба во сне" in a_rules and "творчество во сне" in a_rules and "исследование во сне" in a_rules))
          and "перегрев мыслей" in a_rules
          and "зависшая цель" in a_rules and "убеждения" in a_rules
          and len(edu_errs) >= 3
          and len(adv_errs) >= 4
          and len(deep_errs) >= 3,
          f"Audit поймал все когнитивные, учебные, расширенные и глубокие инварианты: {sorted(a_rules)} (обучение={len(edu_errs)}, аффект/вериф={len(adv_errs)}, калибр/ритмы={len(deep_errs)})")

    print(f"\n{sum(ok)}/{len(ok)} проверок прошло")
    return all(ok)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
