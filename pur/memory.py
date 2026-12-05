"""Долгая память: рефлексия после разговора (сводка, факты, настроение, отношение, портреты) и дневник.

В v1 рефлексия шла раз в 16 сообщений и в группе почти не находила фактов. Здесь:
- после каждой сессии (10 мин тишины) или каждые 20 сообщений;
- роль smart (сильная модель), ответ проверяется: язык русский, JSON целый;
- дневник пишется ночью, когда она ложится на зарядку, на русском и с проверкой длины.
"""
import logging
import re
from datetime import datetime

from . import prompts
from .textutil import day_label, parse_json

log = logging.getLogger("memory")
SESSION_END = 10 * 60
REFLECT_EVERY = 20
MIN_FOR_REFLECT = 4
CYRILLIC = re.compile(r"[а-яё]", re.I)
REFUSAL_RE = re.compile(
    r"(?:я\s*[—–-]?\s*claude|made by anthropic|компани\w+\s+anthropic|i'?m claude|i cannot|"
    r"я не могу (?:написать|выполнить|вести|отыгрывать)|от первого лица как будто|как ии-?ассистент|языковая модель)",
    re.I,
)


def russian(text, min_share=0.5):
    letters = re.findall(r"[a-zа-яё]", text or "", re.I)
    return bool(letters) and len(CYRILLIC.findall(text)) / len(letters) >= min_share


def is_refusal(text):
    return bool(REFUSAL_RE.search(text or ""))


class Keeper:
    def __init__(self, mind):
        self.mind = mind
        self.store, self.clock, self.llm, self.ident = mind.store, mind.clock, mind.llm, mind.ident
        self.busy = set()

    def maybe_reflect(self, cid, session_over=False):
        st = self.mind.conv_state(cid)
        n = st.get("since_reflect", 0)
        if cid in self.busy or n < MIN_FOR_REFLECT:
            return
        if n >= REFLECT_EVERY or session_over:
            self.mind.spawn(self.reflect(cid))

    def due_sessions(self):
        """Разговоры, где сессия закончилась (10 мин тишины) и есть что запомнить."""
        now = self.clock.time()
        out = []
        for c in self.store.all("SELECT id, state FROM convs"):
            st = self.mind.conv_state(c["id"])
            last = max(st.get("last_user_ts", 0), st.get("last_bot_ts", 0))
            if st.get("since_reflect", 0) >= MIN_FOR_REFLECT and now - last > SESSION_END:
                out.append(c["id"])
        return out

    async def reflect(self, cid):
        self.busy.add(cid)
        try:
            await self._reflect(cid)
        except Exception:
            log.exception("рефлексия не удалась")
        finally:
            self.busy.discard(cid)

    async def _reflect(self, cid):
        mind = self.mind
        conv = self.ident.conv(cid)
        iid, st = conv["instance_id"], mind.conv_state(cid)
        n = st.get("since_reflect", 0)
        msgs = mind.recent(cid, min(max(n, 8), 60))
        if not msgs:
            return
        name = mind.char.name
        now = self.clock.time()
        dm = conv["kind"] == "dm"
        speakers = {m["user_id"] for m in msgs if m["user_id"]}
        dialog = "\n".join(
            f"[{self.clock.local(m['ts']):%d.%m %H:%M}] "
            f"{name if m['role'] == 'assistant' else ('id=' + str(m['user_id']) if not dm else 'Он')}: {m['content']}"
            for m in msgs)
        who = [conv["user_id"]] if dm else sorted(speakers)
        # что уже известно — с номерами, чтобы модель могла заменить устаревшее
        known = []
        for uid in who:
            known += self.store.all("SELECT id, about, kind, text FROM facts WHERE instance_id=? AND about=? AND "
                                    "replaced_by IS NULL ORDER BY importance DESC, id DESC LIMIT 60", iid, uid)
        selfs = self.store.all("SELECT id, about, kind, text FROM facts WHERE instance_id=? AND kind='self' AND "
                               "replaced_by IS NULL ORDER BY id DESC LIMIT 30", iid)
        known_ids = {f["id"] for f in known + selfs}
        facts_txt = "\n".join(f"#{f['id']} [{f['kind']}{'' if dm else ', id=' + str(f['about'])}] {f['text']}"
                              for f in known) or "(пока нет)"
        self_txt = "\n".join(f"#{f['id']} {f['text']}" for f in selfs) or "(пока нет)"
        loops = self.store.all("SELECT id, text, ask, due, status FROM loops WHERE instance_id=? AND status IN ('open','asked') "
                               "AND (conv_id=? OR user_id IN (%s)) ORDER BY due" % ",".join("?" * len(who)),
                               iid, cid, *who) if who else []
        loops_txt = "\n".join(f"#{x['id']} {x['text']} (спросить: {x['ask']}; {self.clock.local(x['due']):%d.%m %H:%M}"
                              f"{', уже спрашивала' if x['status'] == 'asked' else ''})" for x in loops) or "(нет)"
        if dm:
            p = self.store.one("SELECT text FROM people WHERE instance_id=? AND user_id=? AND scope='private'",
                               iid, conv["user_id"])
            people_block = f"СОБЕСЕДНИК: id={conv['user_id']}. Твой текущий портрет его: {(p or {}).get('text') or 'пока нет'}"
        else:
            lines = []
            for uid in speakers:
                p = self.store.one("SELECT text FROM people WHERE instance_id=? AND user_id=? AND scope='public'", iid, uid)
                lines.append(f"{uid}: {self.ident.name(uid)} — {(p or {}).get('text') or 'пока нет'}")
            people_block = "УЧАСТНИКИ (id: имя — портрет):\n" + "\n".join(lines)
        bond_block = bond_field = ""
        if dm:
            bond = mind.bond(conv)
            bond_block = prompts.BOND_BLOCK.format(name=name, bond=bond, stage=mind.char.stage(bond).get("name", ""))
            bond_field = prompts.BOND_FIELD.format(step=int(mind.char.bond_step))
        prompt = prompts.REFLECT.format(
            name=name, now=self.clock.now().strftime("%Y-%m-%d %H:%M, %A"), summary=st.get("summary") or "(пока нет)",
            facts=facts_txt, self_facts=self_txt, loops=loops_txt, dialog=dialog, people_block=people_block,
            bond_block=bond_block, bond_field=bond_field,
            about_hint="" if dm else " В группе у каждого факта о человеке укажи \"about\": id участника.")
        reflect_msgs = [{"role": "system", "content": prompts.REFLECT_SYS}, {"role": "user", "content": prompt}]
        raw = await self.llm.chat("smart", reflect_msgs, max_tokens=2000, temperature=0.3, json_mode=True)
        data = None if is_refusal(raw) else parse_json(raw)
        if not data:
            smart_m = self.llm.chain("smart")[0][0]
            chat_m = self.llm.chain("chat")[0][0]
            if chat_m != smart_m:
                log.warning("рефлексия: smart (%s) не дал JSON/отказал — пробую chat (%s)", smart_m, chat_m)
                try:
                    raw2 = await self.llm.chat("chat", reflect_msgs, max_tokens=2000, temperature=0.3, json_mode=True)
                    data = None if is_refusal(raw2) else parse_json(raw2)
                except Exception:
                    data = None
        if not data:
            log.warning("рефлексия: модель вернула не JSON: %r", (raw or "")[:200])
            return
        upd = {"since_reflect": 0}
        summary = str(data.get("summary") or "").strip()
        if summary and russian(summary) and not is_refusal(summary):
            upd["summary"] = summary[:2000]
        mind.patch_conv(cid, **upd)
        mood = str(data.get("mood") or "").strip()
        if mood and russian(mood) and not is_refusal(mood):
            self.store.patch_state("instances", iid, mood=mood[:80])
        added, replaced = self.save_facts(iid, cid, conv, data, known_ids, speakers, now)
        new_loops, closed = self.save_loops(iid, cid, conv, data, {x["id"] for x in loops}, now)
        scope = "private" if dm else "public"
        for uid, text in (data.get("people") or {}).items():
            try:
                uid = int(str(uid).strip().lstrip("id="))
            except ValueError:
                continue
            if uid in speakers and str(text).strip() and not is_refusal(str(text)):
                self.store.run("INSERT OR REPLACE INTO people(instance_id, user_id, scope, text, ts) VALUES(?,?,?,?,?)",
                               iid, uid, scope, str(text).strip()[:600], now)
        delta = 0
        if dm and data.get("bond") is not None:
            try:
                step = mind.char.bond_step
                delta = mind.add_bond(iid, conv["user_id"], max(-step, min(step, float(data["bond"]))), "reflect")
            except (TypeError, ValueError):
                pass
        log.info("рефлексия #%s: фактов +%d (заменено %d), петель +%d (закрыто %d), отношение %+.1f, настроение «%s»",
                 cid, added, replaced, new_loops, closed, delta, mood)

    KINDS = {"fact", "like", "dislike", "person", "work", "plan", "health", "self", "shared"}

    def save_facts(self, iid, cid, conv, data, known_ids, speakers, now):
        dm = conv["kind"] == "dm"
        items = list(data.get("facts") or [])
        items += [{"text": t} for t in data.get("new_facts") or [] if isinstance(t, str)]  # старый формат
        texts = {r["text"].lower() for r in self.store.all("SELECT text FROM facts WHERE instance_id=? AND replaced_by IS NULL", iid)}
        added = replaced = 0
        for f in items:
            if not isinstance(f, dict):
                continue
            text = str(f.get("text") or "").strip()
            if not text or text.lower() in texts or not russian(text):
                continue
            kind = str(f.get("kind") or "fact").lower()
            kind = kind if kind in self.KINDS else "fact"
            about = None
            if kind != "self":
                about = conv["user_id"] if dm else None
                if not dm:
                    try:
                        about = int(str(f.get("about", "")).strip().lstrip("id="))
                    except ValueError:
                        about = None
                    if about not in speakers:
                        continue
            try:
                imp = max(1, min(5, int(f.get("importance") or 2)))
            except (TypeError, ValueError):
                imp = 2
            fid = self.store.run("INSERT INTO facts(instance_id, about, text, source, ts, kind, importance) "
                                 "VALUES(?,?,?,?,?,?,?)", iid, about, text[:300], f"conv:{cid}", now, kind, imp)
            texts.add(text.lower())
            added += 1
            rep = f.get("replaces")
            for old in rep if isinstance(rep, list) else [rep]:
                try:
                    old = int(str(old).lstrip("#"))
                except (TypeError, ValueError):
                    continue
                if old in known_ids:
                    self.store.run("UPDATE facts SET replaced_by=? WHERE id=? AND instance_id=?", fid, old, iid)
                    replaced += 1
        for old in data.get("forget") or []:  # устарело без замены
            try:
                old = int(str(old).lstrip("#"))
            except (TypeError, ValueError):
                continue
            if old in known_ids:
                self.store.run("UPDATE facts SET replaced_by=0 WHERE id=? AND instance_id=?", old, iid)
                replaced += 1
        return added, replaced

    def save_loops(self, iid, cid, conv, data, open_ids, now):
        added = closed = 0
        uid = conv["user_id"] if conv["kind"] == "dm" else None
        her_name = self.mind.char.name.lower()
        for x in data.get("loops") or []:
            if not isinstance(x, dict) or not str(x.get("text") or "").strip():
                continue
            loop_txt = str(x["text"]).strip()
            ask = str(x.get("ask") or "").strip() or f"как прошло: {loop_txt}"
            if is_refusal(loop_txt) or her_name in loop_txt.lower() or her_name in ask.lower():
                continue
            due = self.parse_when(x.get("when"), now)
            if due is None or due < now - 3600:
                continue
            if conv["kind"] != "dm":
                try:
                    uid = int(str(x.get("about", "")).strip().lstrip("id="))
                except ValueError:
                    uid = None
            dup = self.store.val("SELECT id FROM loops WHERE instance_id=? AND status='open' AND lower(text)=lower(?)",
                                 iid, str(x["text"]).strip())
            if dup:
                continue
            self.store.run("INSERT INTO loops(instance_id, conv_id, user_id, text, ask, due, created) VALUES(?,?,?,?,?,?,?)",
                           iid, cid, uid, str(x["text"]).strip()[:200], ask[:200], due, now)
            added += 1
        for lid in data.get("loops_closed") or []:
            try:
                lid = int(str(lid).lstrip("#"))
            except (TypeError, ValueError):
                continue
            if lid in open_ids:
                self.store.run("UPDATE loops SET status='closed', closed=? WHERE id=?", now, lid)
                closed += 1
        return added, closed

    def parse_when(self, when, now):
        """«2026-11-08 15:00» / «2026-11-08» (тогда спросить вечером) → момент, когда уместно спросить."""
        if not when:
            return None
        s = str(when).strip()
        tz = self.clock.tz
        for fmt, after in (("%Y-%m-%d %H:%M", 2 * 3600), ("%Y-%m-%dT%H:%M", 2 * 3600), ("%Y-%m-%d", None)):
            try:
                d = datetime.strptime(s[:16] if "%H" in fmt else s[:10], fmt).replace(tzinfo=tz)
            except ValueError:
                continue
            if after is None:  # только дата — спросить вечером того дня
                return d.replace(hour=19).timestamp()
            return d.timestamp() + after
        return None

    async def write_diary(self, iid, since_ts):
        """Запись о дне по журналу и перепискам этой копии жизни."""
        mind = self.mind
        msgs = self.store.all("SELECT m.role, m.content, m.user_id, c.kind FROM messages m JOIN convs c ON c.id=m.conv_id "
                              "WHERE c.instance_id=? AND m.ts>? ORDER BY m.id LIMIT 200", iid, since_ts)
        events = self.store.all("SELECT text FROM events WHERE instance_id=? AND ts>? ORDER BY ts", iid, since_ts)
        if len(msgs) < 3 and not events:
            return False
        name = mind.char.name
        dialog = "\n".join(f"{name if m['role'] == 'assistant' else 'Он'}: {m['content'][:300]}" for m in msgs[-120:])
        day = day_label(self.clock.local(since_ts + 3600))
        prompt = prompts.DIARY.format(name=name, day=day, dialog=dialog or "(не переписывались)",
                                      events="\n".join(f"- {e['text']}" for e in events) or "(ничего особенного)")
        diary_msgs = [{"role": "system", "content": prompts.DIARY_SYS}, {"role": "user", "content": prompt}]
        roles = ["smart", "smart"]
        smart_m = self.llm.chain("smart")[0][0]
        chat_m = self.llm.chain("chat")[0][0]
        if chat_m != smart_m:
            roles.append("chat")
        for attempt, role in enumerate(roles):
            try:
                text = (await self.llm.chat(role, diary_msgs, max_tokens=1200, temperature=0.7)).strip()
            except Exception as e:
                log.warning("дневник: сбой модели %s: %s", role, str(e)[:120])
                continue
            text = re.sub(r"^```\w*|```$", "", text).strip()
            if russian(text) and not is_refusal(text) and len(text) >= 40 and text[-1:] in ".!?…)»":
                self.store.run("INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
                               iid, None, "day", day, text[:1500], self.clock.time())
                log.info("дневник за %s: %s", day, text[:120])
                return True
            log.warning("дневник не прошёл проверку (попытка %d, %s): %r", attempt + 1, role, text[:120])
        return False
