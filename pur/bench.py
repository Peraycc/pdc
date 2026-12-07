"""Стенд v2: «прожить неделю за минуту» — всё ядро целиком, без сети и без настоящей модели.

Работает настоящее: часы (поддельные, но всё берёт время у них), жизнь, доступность, чтение сообщений,
инициатива, обещания, рефлексия, дневник, детектор повторов, зрение и слух. Подменены только модель
(WeekLLM — правдоподобные ответы по тому, что в промпте) и мессенджер (запоминает отправленное).
Собеседник — по сценарию (ScriptedUser): утро, обед, вечерний разговор, день без связи, ночное
сообщение, фото, голосовое, дело с датой. В конце — проверка журнала (pur/audit.py).

    python tools/week.py --days 7 --seed 1
"""
import asyncio
import json
import os
import random
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
for k, v in (("LLM_API_KEY", "bench"), ("OWNER_TG", "111"), ("TG_ALLOWED_IDS", "111"), ("TG_ADMIN_IDS", "111")):
    os.environ.setdefault(k, v)

from . import prompts  # noqa: E402
from .audit import Audit  # noqa: E402
from .clock import FakeClock  # noqa: E402
from .platforms.base import Incoming, Platform  # noqa: E402
from .store import Store  # noqa: E402

TZ = ZoneInfo("Europe/Moscow")
LIFE_RE = re.compile(r"- сейчас ты ([^;\n,]+)")

HIS = {
    "morning": ["доброе утро", "утро) как спалось?", "привет, я проснулся", "доброе. ты уже встала?"],
    "noon": ["как дела?", "чем занята?", "я на обеде, скучно", "что делаешь?", "смотри, снег пошёл"],
    "evening": ["привет, я дома", "я вернулся", "ну что, как день прошёл?", "фух, наконец-то вечер"],
    "talk": ["а что ты сегодня делала?", "расскажи что-нибудь", "у меня на работе завал", "я сегодня устал",
             "а что ты смотришь сейчас?", "как там твои ловушки?", "миша опять чай пил?", "хаха", "понятно",
             "интересно", "а 03 дома?", "что паяешь?", "погода сегодня мерзкая", "я ужинаю", "ты молодец",
             "а что на завтра планируешь?", "я читал про старые радиоприёмники", "ага", "ну рассказывай"],
    "bye": ["ладно, я спать", "спокойной ночи", "всё, я отключаюсь, завтра рано вставать", "пойду спать, пока"],
    "answer": ["о, круто", "ахах, правда?", "привет) я тут", "ого", "ну ты даёшь"],
}
HER_OPEN = ["", "", "", "ой, ", "слушай, ", "м, ", "ахах, ", "ну ", "о, ", "так, "]
HER_BODY = ["{life} сейчас", "я тут {life}", "звучит тяжело", "ты хоть поел", "у вас тоже снег", "я рада, что ты написал",
            "а я думала, ты занят", "мне нравится, когда ты рассказываешь", "погоди, {life}", "серьёзно",
            "расскажи подробнее", "у меня тоже бывает такое", "а что было дальше", "это смешно", "не знала",
            "миша сегодня опять ворчал", "за окном темнеет рано", "я бы так не смогла", "ну и денёк у тебя",
            "мне бы твоё терпение", "звучит как приключение", "я запомню", "а ты сам как думаешь", "ты устал",
            "интересно, что бы сказала 03", "хорошо, что ты дома", "я пока {life}", "сегодня тихо", "ну рассказывай"]
HER_TAIL = ["", "", "", "?", ")", " =)", "..", " — а у тебя как?", ", кстати"]
SEE = ["кот на подоконнике щурится на снег", "кружка чая и раскрытая тетрадь", "закат над многоэтажками"]

BG_THOUGHTS = [
    ("Интересно проверить осциллографом старую плату усиления, пока паяльник остывает.", 0.56, False, "проверить плату осциллографом"),
    ("Зимой фотоловушка у дальнего ручья чаще снимает хитрых лисиц на рассвете.", 0.80, True, "проверить утренние кадры с ручья"),
    ("Любопытно сопоставить схему выпрямителя из справочника с катушкой на полке.", 0.52, False, "сверить схему выпрямителя"),
    ("Вчерашний прогноз обещал прояснение — вечером можно разглядеть яркий Орион.", 0.62, False, "глянуть вечером на Орион"),
    ("Надо бы перебрать коробку с редкими резисторами и подписать номиналы маркером.", 0.50, False, "подписать номиналы резисторов"),
    ("Миша снова забыл заварник на подоконнике рядом со старой гитарной примочкой.", 0.54, False, "убрать заварник со стола"),
    ("Странно, почему батарея в мороз теряет процент заметно быстрее на открытом поле.", 0.66, False, "следить за расходом батареи в мороз"),
    ("Захотелось дочитать главу про полупроводники и выписать пару хитрых формул в тетрадь.", 0.79, True, "выписать формулы по полупроводникам"),
    ("Забавно наблюдать за воробьями у кормушки, когда ветер сдувает свежий снег с крыши.", 0.55, False, "воробьи у кормушки в метель"),
    ("Стоит сравнить два советских радиоприёмника по чувствительности на коротких волнах.", 0.64, False, "сравнить радиоприёмники на КВ"),
    ("Полезно записать в блокнот порядок шагов для сборки корпуса, чтобы не перепутать винты.", 0.58, False, "записать порядок сборки корпуса"),
    ("Приятно, когда в студии тихо и слышен только ровный гул трансформатора из угла.", 0.48, False, "тишина в студии вечером"),
    ("Хочется разобраться, как лучше защищать датчики влажности от утреннего конденсата.", 0.68, False, "защита датчиков от конденсата"),
    ("Смешно вспомнить, как кабан прошлым ноябрём развернул камеру объективом в сугроб.", 0.81, True, "проверить крепление камеры от кабана"),
    ("Важно не забыть проверить защёлку на окне перед сильным ветром с севера.", 0.57, False, "проверить защёлку окна"),
    ("Попробую найти в шкафу старую кассету с записями синтезатора и послушать фон.", 0.53, False, "найти кассету с синтезатором"),
    ("Удивительно, насколько быстро темнеет в ноябре — фонарь за забором зажигается рано.", 0.51, False, "короткий ноябрьский день"),
    ("Классно было бы доиграть начатую шахматную задачку с жертвой коня на фланге.", 0.60, False, "дорешать шахматную задачку"),
    ("Пора протереть линзу на переносной камере мягкой салфеткой до следующей вылазки.", 0.59, False, "протереть линзу камеры"),
    ("Здорово, что нашлась запасная клемма — теперь блок питания соберётся без скруток.", 0.80, True, "собрать блок питания на новой клемме"),
]

GOAL_POOL = [
    {"title": "Довести до ума четвёртую фотоловушку", "domain": "project", "why": "повесить у дальнего ручья", "priority": 3, "bias_act": "solder", "bias_project": ""},
    {"title": "Дочитать главу по электронике и транзисторам", "domain": "curiosity", "why": "разобраться со схемой фильтра", "priority": 2, "bias_act": "study_el", "bias_project": ""},
    {"title": "Проверить ясное ночное небо и созвездия", "domain": "life", "why": "поймать безветренную ночь", "priority": 2, "bias_act": "stars", "bias_project": ""},
    {"title": "Разобрать задачи по оптике и волнам", "domain": "curiosity", "why": "интересная глава в учебнике", "priority": 2, "bias_act": "study_ph", "bias_project": ""},
    {"title": "Найти тихую тропу по краю поля", "domain": "life", "why": "пройтись засветло и проветриться", "priority": 2, "bias_act": "walk", "bias_project": ""},
    {"title": "Дочитать роман на полке до финала", "domain": "life", "why": "интересно, чем закончится история", "priority": 2, "bias_act": "book", "bias_project": ""},
    {"title": "Отточить эндшпиль и тактику в настольной игре", "domain": "chess", "why": "меньше зевать на поздних ходах", "priority": 2, "bias_act": "game", "bias_project": ""},
    {"title": "Подготовить заметки про радиоприёмники для разговора", "domain": "social", "why": "ему тоже интересны старые радиоприёмники", "priority": 3, "bias_act": "", "bias_project": ""},
]

CONSOLIDATE_EPISODES = [
    "Спокойный день в комнате: возилась с паяльником, следила за погодой и тепло поболтала вечером.",
    "День прошёл бодро — разобрала часть заметок по электронике и успела обменяться парой живых сообщений.",
    "Выходила на свежий воздух, проверяла дела в студии и запомнила, чем он жил на работе.",
    "Тихий ноябрьский день: занималась своими проектами, а к ночи собрала мысли перед зарядкой.",
    "Насыщенный день с мелкими находками и разговором вечером; настроение к ночи ровное и спокойное.",
    "Успела почитать, немного поработать руками и не спеша подвести итоги перед сном.",
    "Неделя складывается ровно: свои дела двигаются, а разговоры становятся теплее и естественнее.",
]

CONSOLIDATE_LESSONS = [
    ("social", "Когда он пишет вечером после тяжёлой работы, лучше отвечать теплее и без лишнего напора"),
    ("self", "Перед выходом на холод стоит заранее проверять запас заряда батареи"),
    ("world", "В ноябре темнеет рано, поэтому все прогулки в поле и лес лучше планировать на первую половину дня"),
    ("general", "Разбивать большие дела на небольшие шаги помогает не бросать начатое на полпути"),
    ("social", "Если собеседник отвечает коротко, не обязательно засыпать его вопросами подряд"),
    ("self", "Короткая пауза между делами помогает замечать важные мелочи вокруг"),
    ("world", "После метели крепления камер на улице стоит проверять внимательнее"),
]

CONSOLIDATE_SEEDS = [
    {"title": "Привести в порядок рабочий стол после пайки", "domain": "life", "why": "легче искать детали", "priority": 2},
    {"title": "Заглянуть в справочник по фильтрам питания", "domain": "curiosity", "why": "пригодится для схемы", "priority": 2},
    {"title": "Проверить заметки по книге перед вечером", "domain": "life", "why": "не потерять нить сюжета", "priority": 1},
    {"title": "Спросить, как идут дела после рабочей недели", "domain": "social", "why": "поддержать живой контакт", "priority": 2},
]

STUDY_POOL = [
    {
        "summary": "Поняла принцип работы колебательного контура: резонанс наступает при равенстве реактивных сопротивлений катушки и конденсатора.",
        "new_gaps": ["как добротность контура влияет на ширину полосы пропускания"],
        "quality": 4,
        "relation": "requires",
        "link_note": "опирается на базовые свойства цепей",
        "hypothesis": {
            "statement": "Увеличение индуктивности при прежней ёмкости снижает резонансную частоту контура",
            "prediction": "С более крупной катушкой приёмник перестроится на более длинные волны",
        },
        "ws_note": "разобрала резонанс колебательного контура, осталась добротность",
    },
    {
        "summary": "Уточнила роль обратной связи в стабилизаторах напряжения: схема сравнивает выход с опорным уровнем и корректирует ток.",
        "new_gaps": ["чем опасен самовозбуд в цепи обратной связи"],
        "quality": 5,
        "relation": "analogous",
        "link_note": "общий принцип автоподстройки по отклонению",
        "hypothesis": {
            "statement": "Шунтирующий керамический конденсатор на питании уменьшает просадки при резкой нагрузке",
            "prediction": "Осциллограф покажет меньше выбросов на линии питания",
        },
        "ws_note": "закрепила принцип обратной связи в стабилизаторах напряжения",
    },
    {
        "summary": "Разобрала поведение оптики на морозе: резкий перенос камеры из тепла на холод вызывает конденсат на холодной линзе.",
        "new_gaps": ["сколько времени нужно для выравнивания температуры в герметичном чехле"],
        "quality": 4,
        "relation": "causes",
        "link_note": "перепад температуры вызывает выпадение влаги",
        "hypothesis": {
            "statement": "Силикагель внутри корпуса фотоловушки заметно снижает запотевание объектива утром",
            "prediction": "На рассветных кадрах станет меньше размытых снимков",
        },
        "ws_note": "изучила защиту оптики фотоловушки от конденсата в мороз",
    },
    {
        "summary": "Повторила основы позиционной оценки в шахматах: контроль центра и активность фигур часто важнее лишней пешки.",
        "new_gaps": ["когда выгодно переходить в ладейный эндшпиль"],
        "quality": 4,
        "relation": "related",
        "link_note": "связано с планированием шагов наперёд",
        "hypothesis": {"statement": "", "prediction": ""},
        "ws_note": "освежила принципы контроля центра и активности фигур",
    },
    {
        "summary": "Систематизировала расчёт делителя напряжения и влияние входного сопротивления следующего каскада на точность измерений.",
        "new_gaps": [],
        "quality": 5,
        "relation": "part_of",
        "link_note": "элемент базовой схемотехники измерений",
        "hypothesis": {
            "statement": "Если сопротивление нагрузки сопоставимо с нижним плечом делителя, напряжение проседает",
            "prediction": "При добавлении буферного повторителя показания выровняются",
        },
        "ws_note": "закрыла пробел по нагрузочному эффекту в делителе напряжения",
    },
    {
        "summary": "Упорядочила знания о распространении коротких волн: ионосфера вечером отражает сигнал дальше, чем днём.",
        "new_gaps": ["как солнечная активность меняет прохождение на КВ"],
        "quality": 3,
        "relation": "analogous",
        "link_note": "похоже на отражение волн в оптике",
        "hypothesis": {"statement": "", "prediction": ""},
        "ws_note": "повторила прохождение коротких волн в ионосфере вечером",
    },
    {
        "summary": "Закрепила приёмы защиты датчиков влажности на улице: мембрана пропускает пар, но отсекает капли и иней.",
        "new_gaps": [],
        "quality": 5,
        "relation": "related",
        "link_note": "пригодится для уличных ловушек и приборов",
        "hypothesis": {"statement": "", "prediction": ""},
        "ws_note": "разобралась с защитой уличных датчиков влажности от инея",
    },
]

CHAPTER_POOL = [
    {
        "title": "Ноябрьские вечера, пайка и тёплая переписка",
        "summary": "За эту неделю я не спеша возилась со своими схемами, следила за фотоловушками и всё спокойнее общалась с ним по вечерам. Стало легче замечать его усталость и не давить лишними вопросами.",
        "themes": ["электроника", "фотоловушки", "вечерние разговоры"],
        "growth_notes": "Научилась лучше чувствовать темп разговора и не спешить с выводами.",
    },
    {
        "title": "Тихий ритм студии и новые наблюдения",
        "summary": "Период прошёл ровно: чередовала чтение, прогулки по полю и работу над мелкими приборами. Наши разговоры стали живее и теплее, появилось больше общих тем.",
        "themes": ["наблюдения", "книги", "доверие"],
        "growth_notes": "Стала точнее проверять свои догадки перед тем, как говорить уверенно.",
    },
    {
        "title": "Зимние проверки и маленькие открытия",
        "summary": "Много внимания ушло на защиту датчиков от холода и разбор старых справочников по радиотехнике. Вместе с этим сохранила спокойный ритм сна и тёплый контакт.",
        "themes": ["радиотехника", "зимняя природа", "самообучение"],
        "growth_notes": "Привыкла разбивать сложные задумки на понятные маленькие шаги.",
    },
]

CREATIVE_START_POOL = [
    {
        "title": "Заметки о зимних следах у ручья",
        "kind": "note",
        "new_steps": ["собрать наблюдения по следам", "добавить советы по настройке фотоловушки"],
        "artifact_append": "На рассвете снег у дальнего ручья хорошо держит следы лисы и зайца. Если ставить камеру чуть выше сугроба, объектив меньше заметает ветром.",
        "workspace_note": "начала заметку о зимних следах у ручья",
    },
    {
        "title": "Мини-эксперимент с тихим фильтром питания",
        "kind": "experiment",
        "new_steps": ["выписать номиналы RC-цепочки", "зафиксировать вывод по пульсациям"],
        "artifact_append": "Попробую сравнить простую RC-цепочку и пару керамических шунтов на входе усилителя, чтобы убрать мелкий гул трансформатора.",
        "workspace_note": "задумала мини-эксперимент с фильтром питания",
    },
    {
        "title": "Короткий этюд о ночном фонаре за забором",
        "kind": "story",
        "new_steps": ["набросать образ зимнего вечера", "дописать спокойную концовку"],
        "artifact_append": "В ноябре фонарь за забором вспыхивает раньше, чем остывает паяльник на столе. В его жёлтом круге снег кажется почти тёплым.",
        "workspace_note": "начала короткий этюд про ночной фонарь",
    },
    {
        "title": "Идея компактного чехла для уличных датчиков",
        "kind": "idea",
        "new_steps": ["продумать вентиляцию от конденсата", "составить список деталей"],
        "artifact_append": "Если закрыть датчик влажности дышащей мембраной и козырьком снизу, утренний иней не собьёт показания.",
        "workspace_note": "набросала идею защитного чехла для датчиков",
    },
]

CREATIVE_STEP_POOL = [
    ("Дополнила набросок конкретными деталями из наблюдений и сверила формулировки.", False, "продвинула творческий черновик"),
    ("Свела все фрагменты в цельную короткую заметку — получилось живо и по делу.", True, "закончила творческий мини-проект"),
]

COUNTERFACTUAL_POOL = [
    {
        "best_option": "ответить спокойно, коротко и без давления",
        "risk": 0.24,
        "avoid": ["резкий тон", "лишние советы без просьбы"],
        "hint": "Сейчас лучше держаться мягкого и спокойного тона.",
    },
    {
        "best_option": "аккуратно уточнить детали и проверить ожидания",
        "risk": 0.30,
        "avoid": ["поспешные выводы"],
        "hint": "Короткое уточнение снимет риск недопонимания.",
    },
]

FACT_CHECK_POOL = [
    {
        "verdict": "verified",
        "reliability": 0.86,
        "evidence": "Утверждение согласуется с базовыми справочными данными и контекстом.",
    },
    {
        "verdict": "disputed",
        "reliability": 0.48,
        "evidence": "Данных недостаточно для окончательного вывода, лучше уточнить источник.",
    },
]

REFLECT_INTERESTS = [
    "старые радиоприёмники",
    "зимние фотоловушки",
    "аналоговая электроника",
    "ночное небо и оптика",
    "шахматные эндшпили",
]


class BenchPlatform(Platform):
    name = "telegram"
    limit = 4000

    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.sent, self.n = [], 0

    async def send(self, chat_id, text, reply_to=None, markup=None):
        self.n += 1
        self.sent.append({"ts": self.clock.time(), "chat": chat_id, "text": text})
        return f"b{self.n}"

    def can_react(self, emoji):
        return True

    async def react(self, chat_id, msg_id, emoji):
        return True

    async def download(self, ref):
        return b"\xff\xd8bench"


class WeekLLM:
    """Правдоподобная «модель»: отвечает по блоку о её жизни, рефлексия и дневник — по шаблону."""

    def __init__(self, rng):
        self.rng = rng
        self.calls, self.stats_rows = [], []
        self.loop_said = False
        self.now_ts = 0
        self.bg_idx = 0
        self.goal_idx = 0
        self.cons_idx = 0
        self.study_idx = 0
        self.chapter_idx = 0
        self.creative_idx = 0
        self.creative_step_idx = 0
        self.cf_idx = 0
        self.fc_idx = 0
        self.reflect_idx = 0
        self.chat_idx = 0

    def chain(self, role):
        if role == "embed":
            return []
        class P:
            name = "bench"
        return [("bench-" + role, P())]

    def stats(self, since):
        return []

    async def close(self):
        pass

    async def transcribe(self, data, filename, mime, language=""):
        self.calls.append(("audio", None))
        return "короче я сегодня наконец закрыл проект, представляешь"

    async def chat(self, role, messages, **kw):
        self.calls.append((role, messages))
        await asyncio.sleep(0)
        if role == "vision":
            return self.rng.choice(SEE)
        if role == "smart":
            sys_p = messages[0]["content"] if messages and isinstance(messages[0].get("content"), str) else ""
            p = messages[-1]["content"] if isinstance(messages[-1]["content"], str) else ""
            if "[BG_THOUGHT]" in sys_p or "[BG_THOUGHT]" in p:
                txt, sal, share_w, ws_note = BG_THOUGHTS[self.bg_idx % len(BG_THOUGHTS)]
                self.bg_idx += 1
                return json.dumps({
                    "thought": txt,
                    "salience": sal,
                    "share_worthy": share_w,
                    "workspace_note": ws_note,
                    "goal_hint": "",
                }, ensure_ascii=False)
            if "[GOAL_REVIEW]" in sys_p or "[GOAL_REVIEW]" in p:
                actives = re.findall(r"#(\d+)\s+\[active,\s*p=\d+,\s*(\d+)%\]", p)
                updates = []
                if actives:
                    gid_s, pct_s = actives[-1]
                    new_p = min(1.0, int(pct_s) / 100.0 + 0.35)
                    updates.append({
                        "id": int(gid_s),
                        "status": "done" if new_p >= 1.0 - 1e-6 else "active",
                        "progress": round(new_p, 2),
                    })
                adds = []
                if len(actives) < 3:
                    adds.append(dict(GOAL_POOL[self.goal_idx % len(GOAL_POOL)]))
                    self.goal_idx += 1
                return json.dumps({"add": adds, "update": updates, "focus_project": ""}, ensure_ascii=False)
            if "[CONSOLIDATE]" in sys_p or "[CONSOLIDATE]" in p:
                idx = self.cons_idx
                self.cons_idx += 1
                ep = CONSOLIDATE_EPISODES[idx % len(CONSOLIDATE_EPISODES)]
                dom, rule = CONSOLIDATE_LESSONS[idx % len(CONSOLIDATE_LESSONS)]
                seeds = [dict(CONSOLIDATE_SEEDS[(idx // 2) % len(CONSOLIDATE_SEEDS)])] if idx % 2 == 0 else []
                return json.dumps({
                    "episode": ep,
                    "beliefs_add": [{"domain": dom, "rule": rule, "confidence": 0.65}],
                    "beliefs_update": [],
                    "goal_seeds": seeds,
                }, ensure_ascii=False)
            if "[STUDY_STEP]" in sys_p or "[STUDY_STEP]" in p:
                item = STUDY_POOL[self.study_idx % len(STUDY_POOL)]
                self.study_idx += 1
                links = []
                m_known = re.search(r"УЖЕ ИЗВЕСТНЫЕ ПОНЯТИЯ[^:]*:\s*\n-\s*([^(\n]+?)\s*\(", p)
                if m_known:
                    links.append({
                        "to": m_known.group(1).strip(),
                        "relation": item["relation"],
                        "note": item["link_note"],
                    })
                closed = []
                m_gap = re.search(r"ОТКРЫТЫЕ ПРОБЕЛЫ:\s*\n-\s*([^\n]+)", p)
                if m_gap and "нет открытых пробелов" not in m_gap.group(1):
                    closed.append(m_gap.group(1).strip())
                return json.dumps({
                    "summary": item["summary"],
                    "closed_gaps": closed,
                    "new_gaps": list(item["new_gaps"]),
                    "recall_quality": item["quality"],
                    "links": links,
                    "hypothesis": dict(item["hypothesis"]),
                    "workspace_note": item["ws_note"],
                }, ensure_ascii=False)
            if "[CHAPTER_CONSOLIDATE]" in sys_p or "[CHAPTER_CONSOLIDATE]" in p:
                ch = CHAPTER_POOL[self.chapter_idx % len(CHAPTER_POOL)]
                self.chapter_idx += 1
                return json.dumps(ch, ensure_ascii=False)
            if "[CREATIVE_STEP]" in sys_p or "[CREATIVE_STEP]" in p:
                is_start = "Режим: start" in p
                if is_start:
                    st_item = CREATIVE_START_POOL[self.creative_idx % len(CREATIVE_START_POOL)]
                    self.creative_idx += 1
                    return json.dumps({
                        "title": st_item["title"],
                        "kind": st_item["kind"],
                        "step_done": 0,
                        "artifact_append": st_item["artifact_append"],
                        "finished": False,
                        "new_steps": list(st_item["new_steps"]),
                        "workspace_note": st_item["workspace_note"],
                    }, ensure_ascii=False)
                append_txt, done_flag, ws_note = CREATIVE_STEP_POOL[self.creative_step_idx % len(CREATIVE_STEP_POOL)]
                self.creative_step_idx += 1
                return json.dumps({
                    "title": "",
                    "kind": "note",
                    "step_done": 1 if done_flag else 0,
                    "artifact_append": append_txt,
                    "finished": done_flag,
                    "new_steps": [],
                    "workspace_note": ws_note,
                }, ensure_ascii=False)
            if "[COUNTERFACTUAL]" in sys_p or "[COUNTERFACTUAL]" in p:
                cf_item = COUNTERFACTUAL_POOL[self.cf_idx % len(COUNTERFACTUAL_POOL)]
                self.cf_idx += 1
                return json.dumps(cf_item, ensure_ascii=False)
            if "[FACT_CHECK]" in sys_p or "[FACT_CHECK]" in p:
                fc_item = FACT_CHECK_POOL[self.fc_idx % len(FACT_CHECK_POOL)]
                self.fc_idx += 1
                return json.dumps(fc_item, ensure_ascii=False)
            if "[SYSTEM2_DEBATE]" in sys_p or "[SYSTEM2_DEBATE]" in p:
                return json.dumps({
                    "logic": "Сначала опереться на факты из разговора и не спешить с выводами.",
                    "critic": "Не звучать как учебник и не перегружать лишними советами.",
                    "empathy": "Собеседнику важно почувствовать спокойное живое участие.",
                    "synthesis": "Ответить тепло, по делу и с бережным вниманием к его состоянию.",
                    "tone_hint": "спокойно и бережно",
                }, ensure_ascii=False)
            if "[RESEARCH_PLAN]" in sys_p or "[RESEARCH_PLAN]" in p:
                if "Шаг 1 " in p:
                    return json.dumps({
                        "queries": ["принцип работы и ключевые особенности"],
                        "focus": "уточнить базовые факты по теме",
                        "stop": False,
                    }, ensure_ascii=False)
                return json.dumps({
                    "queries": [],
                    "focus": "ключевые сведения уже собраны",
                    "stop": True,
                }, ensure_ascii=False)
            if "[RESEARCH_SYNTH]" in sys_p or "[RESEARCH_SYNTH]" in p:
                return json.dumps({
                    "summary": "Собрала ключевые сведения по теме и свела основные закономерности в связный конспект.",
                    "concepts": [{
                        "name": "Исследованная тема",
                        "domain": "tech",
                        "summary": "Базовые принципы и практические наблюдения по теме.",
                        "gaps": [],
                    }],
                    "links": [],
                    "claims": [{
                        "claim": "Ключевые параметры зависят от условий среды и нагрузки",
                        "reliability": 0.84,
                        "evidence": "сводка результатов исследования",
                    }],
                    "gaps_left": [],
                    "done": True,
                }, ensure_ascii=False)
            if "[DOC_INGEST]" in sys_p or "[DOC_INGEST]" in p:
                return json.dumps({
                    "title": "Усвоенный документ",
                    "summary": "Разобрала материал и выделила главные понятия для долговременной памяти.",
                    "concepts": [{
                        "name": "Техническая заметка",
                        "domain": "tech",
                        "summary": "Основные тезисы из присланного документа.",
                        "gaps": [],
                    }],
                    "claims": [],
                    "calc_expressions": [],
                }, ensure_ascii=False)
            if "[CALIBRATE_STYLE]" in sys_p or "[CALIBRATE_STYLE]" in p:
                return json.dumps({
                    "params": {
                        "verbosity": 0.0,
                        "humor": 0.45,
                        "analogy_depth": 0.5,
                        "curiosity_rate": 1.0,
                        "directness": 0.5,
                    },
                    "changelog": "Метрики общения ровные, параметры стиля сохранены без резких сдвигов.",
                }, ensure_ascii=False)
            if "ИЗВЕСТНЫЕ ФАКТЫ" in p:
                loops = []
                if "экзамен" in p and not self.loop_said:
                    self.loop_said = True
                    when = (datetime.fromtimestamp(self.now_ts, TZ) + timedelta(days=2)).strftime("%Y-%m-%d")
                    loops = [{"text": "экзамен по физике", "when": when, "ask": "как сдал физику"}]
                intr = REFLECT_INTERESTS[self.reflect_idx % len(REFLECT_INTERESTS)]
                self.reflect_idx += 1
                return json.dumps({
                    "summary": "Болтали про день, он устаёт на работе.",
                    "mood": "тепло",
                    "facts": [],
                    "loops": loops,
                    "people": {},
                    "bond": 1,
                    "interests": [intr],
                }, ensure_ascii=False)
            if "дневник" in p:
                return self.rng.choice(["Сегодня был тихий день. Он вечером писал, и стало теплее.",
                                        "Возилась с паяльником, потом болтали. Хороший день.",
                                        "За окном снег. Он устал на работе, я старалась его развеселить."])
            if "шахматная память" in p:
                return "Играет осторожно."
            return "{}"
        sysp = messages[0]["content"]
        m = LIFE_RE.search(sysp)
        life = (m.group(1) if m else "сижу у себя").strip().lower()[:60]
        situation = "СЕЙЧАС:" in sysp
        last = messages[-1]["content"] if messages[-1]["role"] == "user" else ""
        bare = re.sub(r"^(\[[^\]]*\]\s*|\([^)]*\)\s*)+", "", last).strip().lower()
        if not situation and bare in ("ага", "понятно", "хаха") and self.rng.random() < 0.5:
            return json.dumps({"thought": "", "decision": "react", "reaction": "👍", "messages": []})
        n = 1 + (self.rng.random() < 0.35)
        body = [b for b in HER_BODY if "{life}" not in b or self.rng.random() < 0.25]
        texts = [(self.rng.choice(HER_OPEN) + self.rng.choice(body) + self.rng.choice(HER_TAIL)).format(life=life)
                 for _ in range(n)]
        if situation:
            texts = [self.rng.choice(["слушай, ", "эй, ", "", "о, ", "ты тут? "]) + self.rng.choice(
                [f"я тут {life}", "вспомнила про тебя", "у меня тут новости", "как ты там?", "ты как, живой?",
                 "смотри, что было", "проснулась уже", "соскучилась немного"]) + self.rng.choice(["", ")", "?", ". у тебя как?"])]
        acts = []
        beat = re.search(r"\(метка ([\w-]+)\)", sysp)
        if beat and "действие story с этой меткой" in sysp and self.rng.random() < 0.7:
            acts.append({"type": "story", "id": beat.group(1)})
            texts = ["слушай, хочу кое-что рассказать о себе"]
        if not situation and self.rng.random() < 0.04:
            acts.append({"type": "promise", "minutes": 20, "text": "дописать ему, чем кончилось"})
        self.chat_idx += 1
        out = {"thought": "отвечу", "decision": "reply", "messages": [{"text": t} for t in texts],
               "actions": acts}
        if self.chat_idx % 8 == 0:
            out["confidence"] = 0.78
        return json.dumps(out, ensure_ascii=False)


class ScriptedUser:
    """Он: пишет по распорядку дня и иногда отвечает на её «первые» сообщения."""

    def __init__(self, mind, plat, clock, rng, start, days):
        self.mind, self.plat, self.clock, self.rng = mind, plat, clock, rng
        self.n = 0
        self.plan = self.make_plan(start, days)
        self.session = None          # вечерний разговор: сколько реплик осталось
        self.seen_sent = 0
        self.log = []

    def make_plan(self, start, days):
        rng, out = self.rng, []
        silent_day = rng.randrange(1, max(2, days))
        for d in range(days):
            day = start + timedelta(days=d)
            if d == silent_day:
                continue  # день без него
            if rng.random() < 0.7:
                out.append((day.replace(hour=8, minute=rng.randrange(10, 55)), "morning", None))
            if rng.random() < 0.4:
                out.append((day.replace(hour=13, minute=rng.randrange(0, 50)), "noon", None))
            if rng.random() < 0.9:
                out.append((day.replace(hour=rng.randrange(19, 22), minute=rng.randrange(0, 59)), "evening", None))
        sp = start + timedelta(days=min(2, days - 1))
        out.append((sp.replace(hour=2, minute=30) + timedelta(days=1), "night", "ты спишь?"))
        out.append(((start + timedelta(days=min(1, days - 1))).replace(hour=20, minute=10), "fact",
                    "кстати, в пятницу у меня экзамен по физике, переживаю"))
        out.append(((start + timedelta(days=min(3, days - 1))).replace(hour=13, minute=20), "photo", None))
        out.append(((start + timedelta(days=min(4, days - 1))).replace(hour=20, minute=40), "voice", None))
        return sorted((t.timestamp(), k, txt) for t, k, txt in out)

    def incoming(self, text, media=None, atts=None):
        self.n += 1
        return Incoming(platform="telegram", chat_id="111", chat_kind="dm", chat_title="Алекс", user_id="111",
                        user_name="Алекс", text=text, msg_id=f"u{self.n}", media=media or [], attachments=atts or [])

    async def say(self, text, **kw):
        self.log.append((self.clock.time(), text or kw.get("media", [""])[0]))
        await self.mind.on_incoming(self.incoming(text, **kw))

    async def step(self, now):
        while self.plan and self.plan[0][0] <= now:
            _, kind, txt = self.plan.pop(0)
            if kind == "photo":
                await self.say("смотри", media=["фото"], atts=[{"kind": "image", "label": "фото", "ref": "p1", "mime": "image/jpeg"}])
            elif kind == "voice":
                await self.say("", media=["голосовое 0:07"], atts=[{"kind": "voice", "label": "голосовое 0:07", "ref": "v1",
                                                                   "duration": 7}])
            else:
                await self.say(txt or self.rng.choice(HIS[kind]))
                if kind == "evening":
                    self.session = {"left": self.rng.randrange(4, 11), "wait_from": now}
        # её новые сообщения
        new = self.plat.sent[self.seen_sent:]
        self.seen_sent = len(self.plat.sent)
        if new:
            if self.session:
                self.session["reply_at"] = now + self.rng.uniform(40, 200)
            elif self.rng.random() < 0.7 and self.clock.local(now).hour in range(8, 24):
                self.session = {"left": self.rng.randrange(1, 4), "reply_at": now + self.rng.uniform(5, 50) * 60, "answer": True}
        s = self.session
        if s and s.get("reply_at") and now >= s["reply_at"]:
            s["reply_at"] = None
            s["left"] -= 1
            if s["left"] <= 0:
                await self.say(self.rng.choice(HIS["bye"]) if self.clock.local(now).hour >= 21 else "ладно, побежал")
                self.session = None
            else:
                await self.say(self.rng.choice(HIS["answer"] if s.pop("answer", False) else HIS["talk"]))
        elif s and not s.get("reply_at") and now - s.get("wait_from", now) > 3 * 3600:
            self.session = None  # она так и не ответила — он ушёл


async def simulate(days=7, seed=1, start=None, step=60, progress=None):
    """Прожить days дней. → (mind, life, user, report)."""
    from .app import build
    os.environ.update(OWNER_TG="111", TG_ALLOWED_IDS="111", TG_ADMIN_IDS="111", FAST_MODE="0")
    random.seed(seed)  # паузы и стиль ответа в ядре — из общего random: неделя должна повторяться
    start = start or datetime(2026, 11, 9, 7, 0, tzinfo=TZ)
    clock = FakeClock(start)
    store = Store(":memory:")
    plat = BenchPlatform(clock)
    llm = WeekLLM(random.Random(seed + 100))
    mind, life = build({"telegram": plat}, clock=clock, store=store, llm=llm, search=None, rng=random.Random(seed))
    mind.search = None
    store.set_setting("fast", "0")  # неделя — всегда обычный режим, даже если в .env FAST_MODE=1
    mind.senses.ffmpeg = None
    user = ScriptedUser(mind, plat, clock, random.Random(seed + 7), start, days)
    end = start.timestamp() + days * 86400
    t = start.timestamp()
    last_day = None
    while t < end:
        t += step
        clock.t = max(clock.t, t)
        llm.now_ts = clock.t
        await user.step(clock.t)
        await life.tick()
        for _ in range(60):  # дать задачам доработать (паузы и «печатает» двигают часы сами)
            await asyncio.sleep(0)
            if not any(not x.done() for x in mind.tasks):
                break
        day = clock.local(clock.t).date()
        if progress and day != last_day:
            last_day = day
            progress(day)
    for _ in range(400):
        await asyncio.sleep(0)
    iid = store.val("SELECT id FROM instances ORDER BY id LIMIT 1")
    report = Audit(mind).run(iid, since=start.timestamp(), until=clock.time())
    report["iid"] = iid
    return mind, life, user, report


def day_report(mind, since, until, iid=None):
    """Как прошёл каждый её день: занятия и сколько переписывались."""
    loc = mind.clock.local
    iid = iid or mind.store.val("SELECT id FROM instances ORDER BY id LIMIT 1")
    tl = Audit(mind).timeline(iid, until)
    msgs = mind.store.all("SELECT role, content, ts FROM messages ORDER BY id")
    lines = []
    d = loc(since).date()
    while datetime.combine(d, datetime.min.time(), TZ).timestamp() < until:
        a = datetime.combine(d, datetime.min.time(), TZ).timestamp()
        b = a + 86400
        acts = [x for x in tl if x[0] < b and x[1] > a and x[1] - x[0] >= 20 * 60]
        his = sum(1 for m in msgs if m["role"] == "user" and a <= m["ts"] < b)
        her = sum(1 for m in msgs if m["role"] == "assistant" and a <= m["ts"] < b)
        lines.append(f"\n{d:%a %d.%m}: он {his}, она {her} сообщений")
        for x in acts:
            lines.append(f"  {loc(max(x[0], a)):%H:%M}–{loc(min(x[1], b)):%H:%M} {x[3]}")
        d += timedelta(days=1)
    return "\n".join(lines)


__all__ = ["simulate", "day_report", "WeekLLM", "ScriptedUser", "prompts"]
