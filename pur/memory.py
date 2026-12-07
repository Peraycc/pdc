"""Долгая память: рефлексия после разговора (сводка, факты, настроение, отношение, портреты) и дневник.

В v1 рефлексия шла раз в 16 сообщений и в группе почти не находила фактов. Здесь:
- после каждой сессии (10 мин тишины) или каждые 20 сообщений;
- роль smart (сильная модель), ответ проверяется: язык русский, JSON целый;
- дневник пишется ночью, когда она ложится на зарядку, на русском и с проверкой длины.
"""
import logging
import re
from datetime import datetime

from . import config, prompts
from .cognition.contracts import is_agi_enabled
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
CONSOLIDATE_COOLDOWN = 20 * 3600

_FALLBACK_CONSOLIDATE_SYS = (
    "[CONSOLIDATE] Ты модуль ночной консолидации эпизодической и процедурной памяти персонажа. "
    "Обобщай опыт дня по-русски и возвращай строго валидный JSON-объект без комментариев."
)
_FALLBACK_CONSOLIDATE = """[CONSOLIDATE] Ты — память персонажа по имени {name}. Подведи ночной итог дня {day}.

ЗАПИСЬ ЗА ДЕНЬ:
{diary}

СОБЫТИЯ ДНЯ:
{events}

НЕРАЗРЕШЁННЫЕ РАСХОЖДЕНИЯ ОЖИДАНИЙ:
{errors}

АКТУАЛЬНЫЕ УБЕЖДЕНИЯ И УРОКИ:
{beliefs}

АКТИВНЫЕ ЦЕЛИ:
{goals}

Пиши по-русски. Верни только JSON:
{{
  "episode": "сжатый эпизодический итог дня от первого лица (2–3 предложения, главное из опыта)",
  "beliefs_add": [{{"domain": "social|self|world|chess|tricky|mc|general", "rule": "короткий практический урок", "confidence": 0.6}}],
  "beliefs_update": [{{"id": 0, "op": "reinforce|contradict|revise", "delta": 0.1, "rule": "новая формулировка при revise или пусто"}}],
  "goal_seeds": [{{"title": "возможная цель на завтра", "domain": "life|social|curiosity|project", "why": "зачем", "priority": 2}}]
}}
Если нечего добавлять в какой-то список — оставь его пустым []."""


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
        self._consolidating = set()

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
        n_lessons, n_errors, n_concepts, n_hyps, tom_upd, n_affect, n_interests, n_claims = self._apply_reflect_cognition(
            iid, conv, data, speakers, now
        )
        extra_parts = []
        if n_lessons:
            extra_parts.append(f"уроков +{n_lessons}")
        if n_errors:
            extra_parts.append(f"ошибок +{n_errors}")
        if n_concepts:
            extra_parts.append(f"понятий +{n_concepts}")
        if n_hyps:
            extra_parts.append(f"гипотез +{n_hyps}")
        if tom_upd:
            extra_parts.append("ToM обновлён")
        if n_affect:
            extra_parts.append(f"аффектов +{n_affect}")
        if n_interests:
            extra_parts.append(f"интересов +{n_interests}")
        if n_claims:
            extra_parts.append(f"утверждений +{n_claims}")
        extra = (", " + ", ".join(extra_parts)) if extra_parts else ""
        log.info("рефлексия #%s: фактов +%d (заменено %d), петель +%d (закрыто %d), отношение %+.1f, настроение «%s»%s",
                 cid, added, replaced, new_loops, closed, delta, mood, extra)

    def _has_table(self, name):
        return bool(self.store.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", name))

    def _is_in_memory_db(self):
        try:
            rows = self.store.db.execute("PRAGMA database_list").fetchall()
            for r in rows:
                if str(r[1]) == "main":
                    return not str(r[2] or "").strip()
        except Exception:
            return True
        return True

    def _parse_int_id(self, raw):
        if raw is None or isinstance(raw, bool):
            return None
        try:
            return int(str(raw).strip().lstrip("#").lstrip("id="))
        except (TypeError, ValueError):
            return None

    def _apply_reflect_cognition(self, iid, conv, data, speakers, now):
        """Применить опциональные lessons, prediction_errors, concepts_learned, user_mental_model, hypotheses, affect, interests и claims из JSON рефлексии."""
        cog = getattr(self.mind, "cognition", None)
        if cog is None:
            return 0, 0, 0, 0, False, 0, 0, 0
        dm = conv["kind"] == "dm"
        beliefs_api = getattr(cog, "beliefs", None)
        metacog_api = getattr(cog, "metacog", None)
        learning_api = getattr(cog, "learning", None)
        tom_api = getattr(cog, "tom", None)
        reasoning_api = getattr(cog, "reasoning", None)
        affect_api = getattr(cog, "affect", None)
        narrative_api = getattr(cog, "narrative", None)
        epistemic_api = getattr(cog, "epistemic", None)
        bus_api = getattr(cog, "event_bus", None)
        n_lessons = n_errors = n_concepts = n_hyps = 0
        n_affect = n_interests = n_claims = 0
        tom_upd = False

        raw_lessons = data.get("lessons")
        if isinstance(raw_lessons, list) and beliefs_api is not None:
            for item in raw_lessons[:5]:
                if not isinstance(item, dict):
                    continue
                rule = str(item.get("rule") or item.get("text") or "").strip()
                if len(rule) < 6 or not russian(rule) or is_refusal(rule):
                    continue
                domain = str(item.get("domain") or "social").strip().lower()[:32] or "social"
                try:
                    conf = max(0.05, min(0.98, float(item.get("confidence", 0.6))))
                except (TypeError, ValueError):
                    conf = 0.6
                about_uid = conv["user_id"] if dm else None
                if not dm:
                    cand_uid = self._parse_int_id(item.get("about_user_id", item.get("about")))
                    if cand_uid in speakers:
                        about_uid = cand_uid
                rep_id = self._parse_int_id(item.get("replaces"))
                try:
                    if (rep_id is not None and self._has_table("beliefs")
                            and self.store.val("SELECT id FROM beliefs WHERE id=? AND instance_id=? AND status='active' "
                                               "AND replaced_by IS NULL", rep_id, iid)):
                        beliefs_api.contradict(iid, rep_id, delta=0.15, replacement_rule=rule[:300], now=now)
                    else:
                        beliefs_api.add_or_reinforce(iid, domain, rule[:300], confidence=conf,
                                                     about_user_id=about_uid, now=now)
                    n_lessons += 1
                except Exception as e:
                    log.warning("рефлексия: не удалось сохранить урок (%s)", str(e)[:160])

        raw_errors = data.get("prediction_errors")
        if isinstance(raw_errors, list) and metacog_api is not None:
            for item in raw_errors[:5]:
                if not isinstance(item, dict):
                    continue
                expected = str(item.get("expected") or "").strip()
                actual = str(item.get("actual") or "").strip()
                if not expected or not actual or is_refusal(expected) or is_refusal(actual):
                    continue
                if not russian(expected + " " + actual):
                    continue
                domain = str(item.get("domain") or "social").strip().lower()[:32] or "social"
                try:
                    surprise = max(0.0, min(1.0, float(item.get("surprise", 0.6))))
                except (TypeError, ValueError):
                    surprise = 0.6
                lesson_raw = str(item.get("lesson") or item.get("lesson_text") or "").strip()
                lesson_text = lesson_raw[:300] if (len(lesson_raw) >= 6 and russian(lesson_raw) and not is_refusal(lesson_raw)) else None
                about_uid = conv["user_id"] if dm else None
                if not dm:
                    cand_uid = self._parse_int_id(item.get("about_user_id", item.get("about")))
                    if cand_uid in speakers:
                        about_uid = cand_uid
                try:
                    metacog_api.record_error(iid, domain, expected[:300], actual[:300], surprise=surprise,
                                             lesson_text=lesson_text, about_user_id=about_uid, now=now)
                    n_errors += 1
                except Exception as e:
                    log.warning("рефлексия: не удалось записать ошибку предсказания (%s)", str(e)[:160])

        raw_concepts = data.get("concepts_learned")
        if (
            isinstance(raw_concepts, list)
            and learning_api is not None
            and is_agi_enabled(self.store, "agi.learning")
        ):
            for item in raw_concepts[:6]:
                if not isinstance(item, dict):
                    continue
                cname = str(item.get("name") or item.get("topic") or "").strip()
                if len(cname) < 2 or is_refusal(cname):
                    continue
                domain = str(item.get("domain") or "general").strip().lower()[:32] or "general"
                summary = str(item.get("summary") or "").strip()
                if summary and is_refusal(summary):
                    summary = ""
                correction = str(item.get("correction") or "").strip()
                if correction and is_refusal(correction):
                    correction = ""
                misconception = str(item.get("misconception") or "").strip()
                if misconception and is_refusal(misconception):
                    misconception = ""
                gaps = item.get("gaps") if item.get("gaps") is not None else item.get("gap")
                try:
                    if correction:
                        if gaps or domain != "general":
                            learning_api.learn_concept(
                                iid, cname, summary="", domain=domain, gaps=gaps, source="reflect", now=now,
                            )
                        cid_c = learning_api.record_correction(
                            iid, cname, misconception=misconception, correction=correction, now=now,
                        )
                        if cid_c:
                            n_concepts += 1
                            if bus_api is not None:
                                try:
                                    bus_api.emit(
                                        iid,
                                        "concept_corrected",
                                        {
                                            "concept_id": cid_c,
                                            "topic": cname,
                                            "domain": domain,
                                            "misconception": misconception,
                                            "correction": correction,
                                        },
                                        source="reflect",
                                        now=now,
                                    )
                                except Exception:
                                    log.debug("рефлексия: не удалось отправить concept_corrected", exc_info=True)
                    elif summary or gaps:
                        cid_c = learning_api.learn_concept(
                            iid, cname, summary=summary, domain=domain, gaps=gaps, source="reflect", now=now,
                        )
                        if cid_c:
                            n_concepts += 1
                            if bus_api is not None:
                                try:
                                    bus_api.emit(
                                        iid,
                                        "concept_learned",
                                        {
                                            "concept_id": cid_c,
                                            "topic": cname,
                                            "domain": domain,
                                            "summary": summary[:200],
                                        },
                                        source="reflect",
                                        now=now,
                                    )
                                except Exception:
                                    log.debug("рефлексия: не удалось отправить concept_learned", exc_info=True)
                except Exception as e:
                    log.warning("рефлексия: не удалось сохранить понятие «%s» (%s)", cname[:40], str(e)[:160])

        raw_tom = data.get("user_mental_model")
        if (
            isinstance(raw_tom, dict)
            and raw_tom
            and tom_api is not None
            and is_agi_enabled(self.store, "agi.tom")
        ):
            target_uid = conv["user_id"] if dm else self._parse_int_id(raw_tom.get("user_id", raw_tom.get("about")))
            if not dm and target_uid not in speakers:
                target_uid = None
            if target_uid is not None:
                tom_payload = dict(raw_tom)
                shared_topic = tom_payload.get("shared_topic")
                if shared_topic:
                    extra_st = [shared_topic] if isinstance(shared_topic, str) else list(shared_topic)
                    cur_sc = tom_payload.get("shared_context")
                    if isinstance(cur_sc, list):
                        tom_payload["shared_context"] = list(cur_sc) + extra_st
                    elif isinstance(cur_sc, str) and cur_sc.strip():
                        tom_payload["shared_context"] = [cur_sc.strip()] + extra_st
                    else:
                        tom_payload["shared_context"] = extra_st
                for field in ("needs", "current_needs", "style_note", "trust_notes"):
                    val = tom_payload.get(field)
                    if isinstance(val, str) and is_refusal(val):
                        tom_payload.pop(field, None)
                try:
                    tom_api.update_from_reflection(iid, target_uid, tom_payload, now=now)
                    tom_upd = True
                except Exception as e:
                    log.warning("рефлексия: не удалось обновить TheoryOfMind (%s)", str(e)[:160])

        raw_hyps = data.get("hypotheses")
        if (
            isinstance(raw_hyps, list)
            and reasoning_api is not None
            and is_agi_enabled(self.store, "agi.reasoning")
        ):
            for item in raw_hyps[:4]:
                if not isinstance(item, dict):
                    continue
                stmt = str(item.get("statement") or item.get("text") or "").strip()
                if len(stmt) < 6 or not russian(stmt) or is_refusal(stmt):
                    continue
                pred = str(item.get("prediction") or "").strip()
                if pred and is_refusal(pred):
                    pred = ""
                domain = str(item.get("domain") or "general").strip().lower()[:32] or "general"
                try:
                    conf = max(0.05, min(0.98, float(item.get("confidence", 0.5))))
                except (TypeError, ValueError):
                    conf = 0.5
                try:
                    if reasoning_api.propose(
                        iid, domain, stmt[:300], prediction=pred[:240], confidence=conf, now=now,
                    ):
                        n_hyps += 1
                except Exception as e:
                    log.warning("рефлексия: не удалось сохранить гипотезу (%s)", str(e)[:160])

        raw_affect = data.get("affect")
        if (
            isinstance(raw_affect, list)
            and affect_api is not None
            and is_agi_enabled(self.store, "agi.affect")
        ):
            valid_types = ("concept", "fact", "event", "person", "place", "topic")
            for item in raw_affect[:5]:
                if not isinstance(item, dict):
                    continue
                target = str(item.get("target") or item.get("target_key") or item.get("label") or "").strip()
                if len(target) < 2 or is_refusal(target):
                    continue
                tt = str(item.get("target_type") or item.get("type") or "topic").strip().lower()
                if tt not in valid_types:
                    tt = "topic"
                label = str(item.get("label") or target).strip()[:120]
                note = str(item.get("note") or "").strip()[:220]
                if note and is_refusal(note):
                    note = ""
                try:
                    val = max(-1.0, min(1.0, float(item.get("valence", 0.0))))
                except (TypeError, ValueError):
                    val = 0.0
                try:
                    aro = max(0.0, min(1.0, float(item.get("arousal", 0.3))))
                except (TypeError, ValueError):
                    aro = 0.3
                try:
                    if affect_api.tag(
                        iid, tt, target[:120], label=label, valence=val, arousal=aro, note=note, now=now,
                    ):
                        n_affect += 1
                except Exception as e:
                    log.warning("рефлексия: не удалось сохранить аффект «%s» (%s)", target[:40], str(e)[:160])

        raw_interests = data.get("interests")
        if (
            isinstance(raw_interests, list)
            and narrative_api is not None
            and is_agi_enabled(self.store, "agi.narrative")
        ):
            for item in raw_interests[:5]:
                if isinstance(item, str):
                    topic = item.strip()
                    delta = 0.12
                elif isinstance(item, dict):
                    topic = str(item.get("topic") or item.get("name") or "").strip()
                    try:
                        delta = max(-1.0, min(1.0, float(item.get("delta", 0.12))))
                    except (TypeError, ValueError):
                        delta = 0.12
                else:
                    continue
                if len(topic) < 2 or is_refusal(topic):
                    continue
                try:
                    int_id = narrative_api.touch_interest(iid, topic[:120], delta=delta, origin="reflect", now=now)
                    if int_id:
                        n_interests += 1
                        if bus_api is not None and self._has_table("interests"):
                            try:
                                irow = self.store.one(
                                    "SELECT topic, weight FROM interests WHERE id=? AND instance_id=?",
                                    int_id, iid,
                                )
                                if irow and float(irow.get("weight") or 0.0) >= 0.75:
                                    bus_api.emit(
                                        iid,
                                        "interest_peak",
                                        {
                                            "interest_id": int(int_id),
                                            "topic": str(irow["topic"]),
                                            "weight": float(irow["weight"]),
                                        },
                                        source="reflect",
                                        now=now,
                                    )
                            except Exception:
                                log.debug("рефлексия: не удалось отправить interest_peak", exc_info=True)
                except Exception as e:
                    log.warning("рефлексия: не удалось обновить интерес «%s» (%s)", topic[:40], str(e)[:160])

        raw_claims = data.get("claims")
        if (
            isinstance(raw_claims, list)
            and epistemic_api is not None
            and is_agi_enabled(self.store, "agi.epistemic")
        ):
            for item in raw_claims[:5]:
                if isinstance(item, str):
                    claim_txt = item.strip()
                    source_kind = "user_claim"
                elif isinstance(item, dict):
                    claim_txt = str(item.get("claim") or item.get("text") or "").strip()
                    source_kind = str(item.get("source") or item.get("source_kind") or "user_claim").strip().lower()
                else:
                    continue
                if len(claim_txt) < 6 or is_refusal(claim_txt):
                    continue
                try:
                    res_c = epistemic_api.record_claim(iid, claim_txt[:360], source_kind=source_kind, now=now)
                    if res_c and res_c.get("id"):
                        n_claims += 1
                except Exception as e:
                    log.warning("рефлексия: не удалось сохранить утверждение (%s)", str(e)[:160])

        return n_lessons, n_errors, n_concepts, n_hyps, tom_upd, n_affect, n_interests, n_claims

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

    def _upsert_belief_direct(self, iid, domain, rule, confidence, now):
        """Прямое добавление/усиление убеждения в таблице beliefs (фоллбек без mind.cognition)."""
        if not self._has_table("beliefs"):
            return None
        norm = " ".join(rule.lower().split())
        existing = self.store.all(
            "SELECT id, rule, confidence FROM beliefs WHERE instance_id=? AND status='active' AND replaced_by IS NULL",
            iid,
        )
        for row in existing:
            if " ".join((row["rule"] or "").lower().split()) == norm:
                new_conf = max(0.05, min(0.98, max(float(row["confidence"]), confidence) + 0.05))
                self.store.run("UPDATE beliefs SET confidence=?, evidence=evidence+1, updated=? WHERE id=? AND instance_id=?",
                               new_conf, now, row["id"], iid)
                return row["id"]
        conf = max(0.05, min(0.98, confidence))
        return self.store.run(
            "INSERT INTO beliefs(instance_id, domain, rule, confidence, evidence, errors, status, created, updated) "
            "VALUES(?,?,?,?,1,0,'active',?,?)",
            iid, domain, rule[:300], conf, now, now,
        )

    def _update_belief_direct(self, iid, old_row, op, delta, replacement, now):
        """Прямое обновление/ревизия убеждения в таблице beliefs (фоллбек без mind.cognition)."""
        if not self._has_table("beliefs"):
            return False
        bid = old_row["id"]
        old_conf = float(old_row.get("confidence") or 0.6)
        if replacement:
            new_id = self._upsert_belief_direct(iid, old_row.get("domain") or "general", replacement, max(0.55, old_conf), now)
            if new_id and new_id != bid:
                self.store.run(
                    "UPDATE beliefs SET status='revised', replaced_by=?, errors=errors+1, updated=? "
                    "WHERE id=? AND instance_id=?",
                    new_id, now, bid, iid,
                )
            return bool(new_id)
        if op in ("contradict", "weaken", "drop") or (delta is not None and delta < 0):
            d = abs(delta) if delta is not None else 0.15
            new_conf = max(0.05, min(0.98, old_conf - d))
            self.store.run(
                "UPDATE beliefs SET confidence=?, errors=errors+1, updated=? WHERE id=? AND instance_id=?",
                new_conf, now, bid, iid,
            )
            return True
        if op in ("reinforce", "confirm") or (delta is not None and delta > 0):
            d = abs(delta) if delta is not None else 0.08
            new_conf = max(0.05, min(0.98, old_conf + d))
            self.store.run(
                "UPDATE beliefs SET confidence=?, evidence=evidence+1, updated=? WHERE id=? AND instance_id=?",
                new_conf, now, bid, iid,
            )
            return True
        return False

    async def consolidate(self, iid: int, since_ts: float) -> bool:
        """Ночная консолидация опыта: эпизодический итог дня, ревизия убеждений, семена целей на завтра."""
        if iid in self._consolidating:
            return False
        now = self.clock.time()
        st = self.store.get_state("instances", iid)
        if now - float(st.get("consolidate_ts") or 0) < CONSOLIDATE_COOLDOWN:
            return False

        self._consolidating.add(iid)
        try:
            day_row = self.store.one(
                "SELECT id, day, text, ts FROM diary WHERE instance_id=? AND kind='day' ORDER BY id DESC LIMIT 1",
                iid,
            )
            fresh_day = day_row if (day_row and float(day_row.get("ts") or 0) >= min(since_ts - 3600, now - 36 * 3600)) else None
            diary_txt = (fresh_day["text"] or "").strip() if fresh_day else ""
            day = (fresh_day["day"] if fresh_day and fresh_day.get("day") else day_label(self.clock.local(since_ts + 3600)))

            events = self.store.all(
                "SELECT text, significance, ts FROM events WHERE instance_id=? AND ts>=? ORDER BY ts LIMIT 40",
                iid, since_ts,
            )
            errors = (
                self.store.all(
                    "SELECT id, domain, expected, actual, surprise, ts FROM prediction_errors "
                    "WHERE instance_id=? AND resolved=0 ORDER BY ts DESC LIMIT 15",
                    iid,
                ) if self._has_table("prediction_errors") else []
            )
            beliefs = (
                self.store.all(
                    "SELECT id, domain, rule, confidence, evidence, errors FROM beliefs "
                    "WHERE instance_id=? AND status='active' AND replaced_by IS NULL "
                    "ORDER BY confidence DESC, updated DESC LIMIT 20",
                    iid,
                ) if self._has_table("beliefs") else []
            )
            goals = (
                self.store.all(
                    "SELECT id, domain, title, priority, progress, status FROM goals "
                    "WHERE instance_id=? AND status='active' ORDER BY priority DESC, updated DESC LIMIT 10",
                    iid,
                ) if self._has_table("goals") else []
            )
            if not diary_txt and not events and not errors:
                return False

            events_txt = "\n".join(f"- {e['text']}" for e in events) or "(ничего особенного)"
            errors_txt = "\n".join(
                f"- #{e['id']} [{e['domain']}] ожидала: {e['expected']} → вышло: {e['actual']} (удивление {e['surprise']:.2f})"
                for e in errors
            ) or "(нет)"
            beliefs_txt = "\n".join(
                f"- #{b['id']} [{b['domain']}, {b['confidence']:.2f}] {b['rule']}"
                for b in beliefs
            ) or "(пока нет)"
            goals_txt = "\n".join(
                f"- #{g['id']} [{g['domain']}, {int(round(float(g.get('progress') or 0) * 100))}%] {g['title']}"
                for g in goals
            ) or "(нет)"

            sys_prompt = getattr(prompts, "CONSOLIDATE_SYS", _FALLBACK_CONSOLIDATE_SYS)
            usr_tmpl = getattr(prompts, "CONSOLIDATE", _FALLBACK_CONSOLIDATE)
            prompt = usr_tmpl.format(
                name=self.mind.char.name,
                day=day,
                diary=diary_txt or "(записи ещё нет)",
                events=events_txt,
                errors=errors_txt,
                beliefs=beliefs_txt,
                goals=goals_txt,
            )
            cons_msgs = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": prompt}]

            roles = ["smart"]
            try:
                smart_c = self.llm.chain("smart") if hasattr(self.llm, "chain") else []
                chat_c = self.llm.chain("chat") if hasattr(self.llm, "chain") else []
                smart_m = smart_c[0][0] if smart_c else ""
                chat_m = chat_c[0][0] if chat_c else ""
                if chat_m and chat_m != smart_m:
                    roles.append("chat")
            except Exception:
                pass

            data = None
            for role in roles:
                try:
                    raw = await self.llm.chat(role, cons_msgs, max_tokens=1500, temperature=0.4, json_mode=True)
                except Exception as e:
                    log.warning("консолидация: сбой модели %s: %s", role, str(e)[:140])
                    continue
                if is_refusal(raw):
                    log.warning("консолидация: отказ модели %s", role)
                    continue
                parsed = parse_json(raw)
                if isinstance(parsed, dict):
                    data = parsed
                    break
                log.warning("консолидация: %s вернула не JSON: %r", role, (raw or "")[:160])

            if not data:
                return False

            cog = getattr(self.mind, "cognition", None)
            beliefs_api = getattr(cog, "beliefs", None) if cog is not None else None
            goals_api = getattr(cog, "goals", None) if cog is not None else None
            beliefs_by_id = {b["id"]: b for b in beliefs}

            applied = False
            ep_saved = False
            b_added = b_updated = g_added = 0

            # 1. Сжатый эпизодический итог дня
            episode = str(data.get("episode") or "").strip()
            episode = re.sub(r"^```\w*|```$", "", episode).strip()
            if len(episode) >= 25 and russian(episode) and not is_refusal(episode):
                self.store.run(
                    "INSERT INTO diary(instance_id, conv_id, kind, day, text, ts) VALUES(?,?,?,?,?,?)",
                    iid, None, "episode", day, episode[:1500], now,
                )
                ep_saved = True
                applied = True

            # 2. Новые/усиленные убеждения
            add_items = data.get("beliefs_add")
            if not isinstance(add_items, list):
                add_items = data.get("lessons") if isinstance(data.get("lessons"), list) else []
            for item in add_items[:5]:
                if not isinstance(item, dict):
                    continue
                rule = str(item.get("rule") or item.get("text") or "").strip()
                if len(rule) < 6 or not russian(rule) or is_refusal(rule):
                    continue
                domain = str(item.get("domain") or "general").strip().lower()[:32] or "general"
                try:
                    conf = max(0.05, min(0.98, float(item.get("confidence", 0.6))))
                except (TypeError, ValueError):
                    conf = 0.6
                try:
                    if beliefs_api is not None:
                        beliefs_api.add_or_reinforce(iid, domain, rule[:300], confidence=conf, now=now)
                    else:
                        self._upsert_belief_direct(iid, domain, rule[:300], conf, now)
                    b_added += 1
                    applied = True
                except Exception as e:
                    log.warning("консолидация: не удалось добавить убеждение (%s)", str(e)[:160])

            # 3. Обновление / ревизия существующих убеждений
            upd_items = data.get("beliefs_update")
            if isinstance(upd_items, list):
                for item in upd_items[:5]:
                    if not isinstance(item, dict):
                        continue
                    bid = self._parse_int_id(item.get("id"))
                    if bid is None or bid not in beliefs_by_id:
                        continue
                    old_row = beliefs_by_id[bid]
                    op = str(item.get("op") or item.get("action") or "").strip().lower()
                    delta = None
                    if item.get("delta") is not None:
                        try:
                            delta = float(item.get("delta"))
                        except (TypeError, ValueError):
                            delta = None
                    rep_raw = str(item.get("replacement_rule") or item.get("new_rule")
                                  or item.get("rule") or item.get("text") or "").strip()
                    same_rule = " ".join(rep_raw.lower().split()) == " ".join((old_row.get("rule") or "").lower().split())
                    replacement = (
                        rep_raw[:300]
                        if (op not in ("reinforce", "confirm") and not same_rule
                            and len(rep_raw) >= 6 and russian(rep_raw) and not is_refusal(rep_raw))
                        else None
                    )
                    try:
                        if beliefs_api is not None:
                            if replacement:
                                beliefs_api.contradict(iid, bid, delta=abs(delta) if delta is not None else 0.15,
                                                       replacement_rule=replacement, now=now)
                                b_updated += 1
                                applied = True
                            elif op in ("contradict", "weaken", "drop") or (delta is not None and delta < 0):
                                beliefs_api.contradict(iid, bid, delta=abs(delta) if delta is not None else 0.15,
                                                       replacement_rule=None, now=now)
                                b_updated += 1
                                applied = True
                            elif op in ("reinforce", "confirm") or (delta is not None and delta > 0):
                                d = abs(delta) if delta is not None else 0.08
                                new_c = min(0.98, max(0.05, float(old_row.get("confidence") or 0.6) + d))
                                beliefs_api.add_or_reinforce(iid, old_row["domain"], old_row["rule"],
                                                             confidence=new_c, now=now)
                                b_updated += 1
                                applied = True
                        else:
                            if self._update_belief_direct(iid, old_row, op, delta, replacement, now):
                                b_updated += 1
                                applied = True
                    except Exception as e:
                        log.warning("консолидация: не удалось обновить убеждение #%s (%s)", bid, str(e)[:160])

            # 4. 0–2 семени новых целей на завтра (в пределах лимита < 5 активных)
            seeds = data.get("goal_seeds")
            if isinstance(seeds, list) and goals_api is not None and self._has_table("goals"):
                active_rows = self.store.all("SELECT title FROM goals WHERE instance_id=? AND status='active'", iid)
                active_cnt = len(active_rows)
                active_titles = {(r["title"] or "").strip().lower() for r in active_rows}
                for seed in seeds[:2]:
                    if active_cnt >= 5:
                        break
                    if isinstance(seed, str):
                        title = seed.strip()
                        domain, why, prio, bias_act, bias_proj = "life", "", 2, "", ""
                    elif isinstance(seed, dict):
                        title = str(seed.get("title") or seed.get("text") or "").strip()
                        domain = str(seed.get("domain") or "life").strip().lower()[:32] or "life"
                        why = str(seed.get("why") or "").strip()[:200]
                        try:
                            prio = max(1, min(3, int(seed.get("priority") or 2)))
                        except (TypeError, ValueError):
                            prio = 2
                        bias_act = str(seed.get("bias_act") or "").strip()[:40]
                        bias_proj = str(seed.get("bias_project") or "").strip()[:40]
                    else:
                        continue
                    if len(title) < 4 or not russian(title) or is_refusal(title) or title.lower() in active_titles:
                        continue
                    try:
                        goals_api.add(iid, title[:160], domain=domain, why=why, priority=prio,
                                      bias_act=bias_act, bias_project=bias_proj, now=now)
                        active_titles.add(title.lower())
                        active_cnt += 1
                        g_added += 1
                        applied = True
                    except Exception as e:
                        log.warning("консолидация: не удалось добавить цель (%s)", str(e)[:160])

            if not applied:
                return False

            # Помечаем обработанные prediction_errors как resolved=1 и фиксируем consolidate_ts атомарно
            if errors and self._has_table("prediction_errors"):
                err_ids = [e["id"] for e in errors]
                self.store.run(
                    f"UPDATE prediction_errors SET resolved=1 WHERE instance_id=? "
                    f"AND id IN ({','.join('?' * len(err_ids))})",
                    iid, *err_ids,
                )
            self.store.patch_state("instances", iid, consolidate_ts=now)
            log.info("консолидация #%s (%s): эпизод=%s, убеждений +%d/обн %d, целей +%d, ошибок закрыто %d",
                     iid, day, "да" if ep_saved else "нет", b_added, b_updated, g_added, len(errors))

            # Ежедневная самодиагностика и адаптивный бюджет (в отдельном try/except).
            diag_api = getattr(cog, "diagnostics", None) if cog is not None else None
            if diag_api is not None and is_agi_enabled(self.store):
                try:
                    diag_api.run_daily(iid, self.mind, now=now)
                except Exception:
                    log.exception("самодиагностика #%s не удалась", iid)

            # Еженедельное сведение автобиографической главы (в отдельном try/except, раз в chapter_days дней).
            narr_api = getattr(cog, "narrative", None) if cog is not None else None
            if narr_api is not None and is_agi_enabled(self.store, "agi.narrative"):
                try:
                    raw_cd = self.store.setting("agi.chapter_days")
                    try:
                        chapter_days = max(1, int(float(raw_cd))) if raw_cd is not None else max(1, int(getattr(config, "AGI_CHAPTER_DAYS", 7)))
                    except (TypeError, ValueError):
                        chapter_days = 7
                    last_ch = (
                        self.store.one(
                            "SELECT period_end, created FROM life_chapters WHERE instance_id=? "
                            "ORDER BY COALESCE(period_end, created) DESC, id DESC LIMIT 1",
                            iid,
                        )
                        if self._has_table("life_chapters")
                        else None
                    )
                    last_ch_ts = float(last_ch["period_end"] or last_ch["created"] or 0.0) if last_ch else 0.0
                    if last_ch is None or (now - last_ch_ts) >= chapter_days * 86400.0:
                        await narr_api.consolidate_chapter(iid, self.mind, now=now)
                except Exception:
                    log.exception("консолидация главы жизни #%s не удалась", iid)

            # Проспективный майнинг ритмов и годовщин (zero-LLM, в отдельном try/except).
            prosp_api = getattr(cog, "prospective", None) if cog is not None else None
            if prosp_api is not None and is_agi_enabled(self.store, "agi.prospective"):
                try:
                    prosp_api.detect_rhythms(iid, now=now)
                except Exception:
                    log.exception("майнинг ритмов #%s не удался", iid)

            # Еженедельная самокалибровка стиля (охранник >= 7 дней внутри calibrate).
            cal_api = getattr(cog, "calibration", None) if cog is not None else None
            if cal_api is not None and is_agi_enabled(self.store, "agi.calibration"):
                try:
                    await cal_api.calibrate(iid, mind=self.mind, now=now)
                except Exception:
                    log.exception("самокалибровка стиля #%s не удалась", iid)

            # Ночной экспорт в Obsidian Vault (строго пропускается для :memory:, FakeClock и офлайна).
            vault_api = getattr(cog, "vault", None) if cog is not None else None
            is_fake_clock = type(self.clock).__name__ == "FakeClock"
            is_offline = bool(getattr(self.mind, "offline", False)) or bool(
                getattr(getattr(getattr(self.mind, "sim", None), "weather", None), "offline", False)
            )
            if (
                vault_api is not None
                and is_agi_enabled(self.store, "agi.vault")
                and not self._is_in_memory_db()
                and not is_fake_clock
                and not is_offline
            ):
                try:
                    vault_api.export_vault(iid, now=now)
                except Exception:
                    log.exception("экспорт Obsidian Vault #%s не удался", iid)

            return True
        finally:
            self._consolidating.discard(iid)
