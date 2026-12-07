"""CreativeStudio: автономные творческие мини-проекты Пур.

Позволяет Пур задумывать и шаг за шагом развивать небольшие заметки, эксперименты,
короткие истории, идеи, постройки или учебные проекты на стыке её интересов и понятий:
- держит не более 3 одновременно активных проектов на инстанс (при превышении автоматически
  ставит на паузу самый старый активный проект);
- новые проекты создаются с `shared=2` (не спамят инициативой до завершения);
- при завершении (`finished=True`) переводит проект в `status='done'`, `completed=now`,
  `shared=0` (чтобы `Initiative` могла естественно поделиться готовым артефактом) и кладёт
  короткую заметку в `GlobalWorkspace`.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

from .. import prompts
from ..memory import is_refusal
from ..repeats import norm as norm_text
from ..textutil import parse_json
from .contracts import get_mind_config, is_agi_enabled

log = logging.getLogger("cognition.creativity")

MAX_ACTIVE_PROJECTS = 3
MAX_ARTIFACT_CHARS = 4000
MAX_STEPS = 12
CREATIVE_STATE_KEY = "cognition_creative"

VALID_KINDS: frozenset[str] = frozenset({
    "note",
    "experiment",
    "story",
    "idea",
    "mc_build",
    "study_project",
})

VALID_STATUSES: frozenset[str] = frozenset({
    "active",
    "paused",
    "done",
    "abandoned",
})

_KIND_LABELS_RU: dict[str, str] = {
    "note": "заметка",
    "experiment": "эксперимент",
    "story": "история",
    "idea": "идея",
    "mc_build": "постройка",
    "study_project": "исследование",
}

_FALLBACK_CREATIVE_SYS = (
    "[CREATIVE_STEP] Ты модуль автономных творческих мини-проектов цифрового персонажа. "
    "Возвращай строго один валидный JSON-объект по схеме, без комментариев."
)

_FALLBACK_CREATIVE = """[CREATIVE_STEP] Творческий шаг персонажа {name}.
Режим: {mode}
Текущий проект: {project}
План шагов: {steps}
Текущий черновик: {artifact}
Интересы: {interests}
Известные понятия: {concepts}

Верни строго один JSON-объект:
{{"title": "...", "kind": "note|experiment|story|idea", "step_done": 0, "artifact_append": "...", "finished": false, "new_steps": [], "workspace_note": ""}}"""


def _clean_text(text: Any, limit: int = 240) -> str:
    return " ".join(str(text or "").split()).strip()[:limit]


def _clean_multiline(text: Any, limit: int = MAX_ARTIFACT_CHARS) -> str:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    lines = [" ".join(line.split()) for line in raw.split("\n")]
    compact = "\n".join(lines).strip()
    if len(compact) <= limit:
        return compact
    return compact[: max(1, limit - 1)].rstrip() + "…"


def _clean_kind(kind: Any) -> str:
    k = str(kind or "note").strip().lower()
    return k if k in VALID_KINDS else "note"


def _as_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on", "да")
    return False


def _parse_steps(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                items = parsed if isinstance(parsed, list) else [s]
            except ValueError:
                items = [s]
        else:
            items = [s]
    elif isinstance(raw, Sequence):
        items = list(raw)
    else:
        return []

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in items:
        if isinstance(it, dict):
            txt = _clean_text(it.get("text") or it.get("title") or it.get("step") or "", 160)
            done = _as_bool(it.get("done", False))
        elif isinstance(it, str):
            txt = _clean_text(it, 160)
            done = False
        else:
            continue
        if not txt:
            continue
        nt = norm_text(txt) or txt.lower()
        if nt in seen:
            continue
        seen.add(nt)
        out.append({"text": txt, "done": done})
        if len(out) >= MAX_STEPS:
            break
    return out


def _append_artifact(existing: str, addition: str, max_chars: int = MAX_ARTIFACT_CHARS) -> str:
    old = _clean_multiline(existing, max_chars)
    add = _clean_multiline(addition, max_chars)
    if not add:
        return old
    if not old:
        return add[:max_chars]
    if add in old:
        return old
    combined = f"{old}\n\n{add}"
    if len(combined) <= max_chars:
        return combined
    return combined[: max(1, max_chars - 1)].rstrip() + "…"


class CreativeStudio:
    """Управление автономными творческими мини-проектами персонажа."""

    def __init__(self, store: Any, clock: Any, workspace: Any = None):
        self.store = store
        self.clock = clock
        self.workspace = workspace

    def _now(self, now: float | None = None) -> float:
        return float(now) if now is not None else float(self.clock.time())

    def _has_table(self, name: str) -> bool:
        return bool(
            self.store.val(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                name,
            )
        )

    def _row_to_dict(self, row: dict[str, Any]) -> dict[str, Any]:
        d = dict(row)
        d["steps"] = _parse_steps(d.get("steps"))
        return d

    def _enforce_active_cap(
        self,
        iid: int,
        max_allowed: int,
        t: float,
        exclude_id: int | None = None,
    ) -> int:
        rows = self.store.all(
            "SELECT id, updated, created FROM creative_projects "
            "WHERE instance_id=? AND status='active' "
            "ORDER BY updated ASC, created ASC, id ASC",
            iid,
        )
        if exclude_id is not None:
            rows = [r for r in rows if int(r["id"]) != int(exclude_id)]
        excess = len(rows) - max_allowed
        if excess <= 0:
            return 0
        paused = 0
        for r in rows[:excess]:
            self.store.run(
                "UPDATE creative_projects SET status='paused', updated=? "
                "WHERE id=? AND instance_id=?",
                t, r["id"], iid,
            )
            paused += 1
        return paused

    def _valid_goal_id(self, iid: int, goal_id: int | None) -> int | None:
        if goal_id is None or isinstance(goal_id, bool):
            return None
        try:
            gid = int(goal_id)
        except (TypeError, ValueError):
            return None
        if not self._has_table("goals"):
            return None
        exists = self.store.val(
            "SELECT id FROM goals WHERE id=? AND instance_id=?",
            gid, iid,
        )
        return gid if exists else None

    def create(
        self,
        iid: int,
        title: str,
        kind: str = "note",
        inspiration: str = "",
        steps: Sequence[Any] | None = None,
        goal_id: int | None = None,
        now: float | None = None,
    ) -> int:
        """Создать творческий мини-проект (кап <= 3 активных, старт shared=2)."""
        clean_title = _clean_text(title, 160)
        if not clean_title:
            return 0
        t = self._now(now)
        clean_kind = _clean_kind(kind)
        clean_insp = _clean_text(inspiration, 300)
        clean_steps = _parse_steps(steps)
        valid_gid = self._valid_goal_id(iid, goal_id)

        # Дедупликация среди активных проектов по нормализованному заголовку.
        nt = norm_text(clean_title)
        if nt:
            for existing in self.store.all(
                "SELECT * FROM creative_projects WHERE instance_id=? AND status='active'",
                iid,
            ):
                if norm_text(existing["title"]) == nt:
                    old_steps = _parse_steps(existing.get("steps"))
                    merged_steps = old_steps or clean_steps
                    new_insp = clean_insp or existing.get("inspiration") or ""
                    new_gid = valid_gid if valid_gid is not None else existing.get("goal_id")
                    self.store.run(
                        "UPDATE creative_projects SET kind=?, inspiration=?, goal_id=?, "
                        "steps=?, updated=? WHERE id=? AND instance_id=?",
                        clean_kind, new_insp, new_gid,
                        json.dumps(merged_steps, ensure_ascii=False), t,
                        existing["id"], iid,
                    )
                    return int(existing["id"])

        self._enforce_active_cap(iid, MAX_ACTIVE_PROJECTS - 1, t)
        pid = self.store.run(
            "INSERT INTO creative_projects("
            "instance_id, title, kind, inspiration, goal_id, status, steps, "
            "artifact, shared, created, updated, completed"
            ") VALUES(?,?,?,?,?,'active',?,'',2,?,?,NULL)",
            iid, clean_title, clean_kind, clean_insp, valid_gid,
            json.dumps(clean_steps, ensure_ascii=False), t, t,
        )
        return int(pid)

    def start_project(
        self,
        iid: int,
        title: str,
        kind: str = "note",
        inspiration: str = "",
        steps: Sequence[Any] | None = None,
        goal_id: int | None = None,
        now: float | None = None,
    ) -> int:
        """Алиас контракта `CreativeStudioProto.start_project` -> `create`."""
        return self.create(
            iid, title, kind=kind, inspiration=inspiration,
            steps=steps, goal_id=goal_id, now=now,
        )

    def get(self, iid: int, project_id: int) -> dict[str, Any] | None:
        row = self.store.one(
            "SELECT * FROM creative_projects WHERE id=? AND instance_id=?",
            int(project_id), iid,
        )
        return self._row_to_dict(row) if row is not None else None

    def list_all(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        lim = max(0, int(limit))
        if lim == 0:
            return []
        if status and str(status).strip().lower() in VALID_STATUSES:
            st = str(status).strip().lower()
            rows = self.store.all(
                "SELECT * FROM creative_projects WHERE instance_id=? AND status=? "
                "ORDER BY updated DESC, id DESC LIMIT ?",
                iid, st, lim,
            )
        else:
            rows = self.store.all(
                "SELECT * FROM creative_projects WHERE instance_id=? "
                "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 "
                "WHEN 'done' THEN 2 ELSE 3 END, updated DESC, id DESC LIMIT ?",
                iid, lim,
            )
        return [self._row_to_dict(r) for r in rows]

    def list_projects(
        self,
        iid: int,
        status: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Алиас контракта `CreativeStudioProto.list_projects` -> `list_all`."""
        return self.list_all(iid, status=status, limit=limit)

    def delete(self, iid: int, project_id: int) -> bool:
        cur = self.store.db.execute(
            "DELETE FROM creative_projects WHERE id=? AND instance_id=?",
            (int(project_id), iid),
        )
        return cur.rowcount > 0

    def creative_count_today(self, iid: int, now: float | None = None) -> int:
        t = self._now(now)
        day = self.clock.local(t).strftime("%Y-%m-%d")
        if not self.store.val("SELECT id FROM instances WHERE id=?", iid):
            return 0
        st = self.store.get_state("instances", iid) or {}
        rec = st.get(CREATIVE_STATE_KEY) or {}
        if isinstance(rec, dict) and rec.get("day") == day:
            return int(rec.get("count") or 0)
        return 0

    def _bump_creative_count(self, iid: int, t: float) -> int:
        day = self.clock.local(t).strftime("%Y-%m-%d")
        cur = self.creative_count_today(iid, t) + 1
        if self.store.val("SELECT id FROM instances WHERE id=?", iid):
            self.store.patch_state("instances", iid, **{CREATIVE_STATE_KEY: {"day": day, "count": cur}})
        return cur

    def _gather_context(self, iid: int) -> tuple[str, str]:
        interests_txt = "(пока не зафиксированы)"
        if self._has_table("interests"):
            rows = self.store.all(
                "SELECT topic, weight FROM interests WHERE instance_id=? "
                "ORDER BY weight DESC, last_engaged DESC LIMIT 6",
                iid,
            )
            if rows:
                interests_txt = "\n".join(
                    f"- {r['topic']} ({float(r['weight'] or 0.5):.2f})" for r in rows
                )

        concepts_txt = "(пока нет)"
        if self._has_table("concepts"):
            rows = self.store.all(
                "SELECT name, domain, summary FROM concepts WHERE instance_id=? "
                "ORDER BY mastery DESC, updated DESC LIMIT 6",
                iid,
            )
            if rows:
                concepts_txt = "\n".join(
                    f"- {r['name']} ({r['domain']}): {str(r.get('summary') or '')[:90]}".rstrip(": ")
                    for r in rows
                )
        return interests_txt, concepts_txt

    def _resolve_workspace(self, mind: Any) -> Any:
        if self.workspace is not None:
            return self.workspace
        cog = getattr(mind, "cognition", None)
        return getattr(cog, "workspace", None) if cog is not None else None

    async def advance_project(
        self,
        iid: int,
        mind: Any,
        now: float | None = None,
        project_id: int | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Запустить новый творческий мини-проект или продвинуть текущий на один шаг через smart-LLM."""
        t = self._now(now)
        if not force:
            if not is_agi_enabled(self.store, "agi.creative"):
                return None
            cfg = get_mind_config(self.store)
            if cfg["agi.max_creative_day"] <= 0:
                return None
            if self.creative_count_today(iid, t) >= cfg["agi.max_creative_day"]:
                return None

        llm = getattr(mind, "llm", None)
        if llm is None:
            return None

        target: dict[str, Any] | None = None
        mode = "start"

        if project_id is not None:
            row = self.store.one(
                "SELECT * FROM creative_projects WHERE id=? AND instance_id=?",
                int(project_id), iid,
            )
            if row is None or row.get("status") in ("done", "abandoned"):
                return None
            target = self._row_to_dict(row)
            mode = "step"
        else:
            active = self.store.all(
                "SELECT * FROM creative_projects WHERE instance_id=? AND status='active' "
                "ORDER BY updated ASC, id ASC",
                iid,
            )
            if active:
                target = self._row_to_dict(active[0])
                mode = "step"
            else:
                mode = "start"

        char = getattr(mind, "char", None)
        name = char.name if char is not None else "Пур"
        interests_txt, concepts_txt = self._gather_context(iid)

        if target is not None:
            project_txt = f"«{target['title']}» (вид: {target['kind']})"
            if target.get("inspiration"):
                project_txt += f" — вдохновение: {target['inspiration']}"
            steps_txt = "\n".join(
                f"{i}. [{'x' if st.get('done') else ' '}] {st.get('text', '')}"
                for i, st in enumerate(target.get("steps") or [])
            ) or "(план ещё не расписан)"
            artifact_txt = (target.get("artifact") or "")[-1400:] or "(черновик пока пуст)"
        else:
            project_txt = "(нет — придумай новый небольшой проект)"
            steps_txt = "(наметь 2–4 коротких шага)"
            artifact_txt = "(пока пуст)"

        sys_prompt = getattr(prompts, "CREATIVE_SYS", _FALLBACK_CREATIVE_SYS)
        user_tpl = getattr(prompts, "CREATIVE", _FALLBACK_CREATIVE)
        user_prompt = user_tpl.format(
            name=name,
            mode=mode,
            project=project_txt,
            steps=steps_txt,
            artifact=artifact_txt,
            interests=interests_txt,
            concepts=concepts_txt,
        )

        try:
            raw = await llm.chat(
                "smart",
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=550,
                temperature=0.75,
                json_mode=True,
            )
        except Exception as e:
            log.warning("творческий шаг #%s: сбой модели: %s", iid, str(e)[:160])
            return None

        data = parse_json(raw)
        if not isinstance(data, dict) or not data:
            return None

        title_raw = _clean_text(data.get("title") or "", 160)
        kind_raw = data.get("kind")
        append_raw = _clean_multiline(data.get("artifact_append") or "", 1600)
        ws_note = _clean_text(data.get("workspace_note") or "", 180)
        finished = _as_bool(data.get("finished", False))

        raw_step_done = data.get("step_done", -1)
        try:
            step_done = -1 if isinstance(raw_step_done, bool) or raw_step_done is None else int(raw_step_done)
        except (TypeError, ValueError):
            step_done = -1

        added_steps = _parse_steps(data.get("new_steps"))

        if append_raw and is_refusal(append_raw):
            return None
        if title_raw and is_refusal(title_raw):
            return None

        if mode == "start":
            final_title = title_raw or (append_raw.splitlines()[0][:80] if append_raw else "")
            if len(final_title) < 3 and len(append_raw) < 6:
                return None
            final_title = _clean_text(final_title or "Творческая заметка", 160)
            final_kind = _clean_kind(kind_raw)
            steps_list = list(added_steps)
            if 0 <= step_done < len(steps_list):
                steps_list[step_done]["done"] = True
            insp = ""
            if interests_txt and not interests_txt.startswith("("):
                insp = interests_txt.splitlines()[0].lstrip("- ").strip()[:160]
            pid = self.create(
                iid, final_title, kind=final_kind, inspiration=insp,
                steps=steps_list, now=t,
            )
            if not pid:
                return None
            new_artifact = _append_artifact("", append_raw, MAX_ARTIFACT_CHARS)
            new_status = "done" if finished else "active"
            new_shared = 0 if finished else 2
            completed_ts = t if finished else None
            self.store.run(
                "UPDATE creative_projects SET steps=?, artifact=?, status=?, shared=?, "
                "updated=?, completed=? WHERE id=? AND instance_id=?",
                json.dumps(steps_list, ensure_ascii=False),
                new_artifact, new_status, new_shared, t, completed_ts, pid, iid,
            )
        else:
            assert target is not None
            pid = int(target["id"])
            if not append_raw and step_done < 0 and not finished and not added_steps:
                return None
            steps_list = list(target.get("steps") or [])
            if 0 <= step_done < len(steps_list):
                steps_list[step_done]["done"] = True
            if added_steps:
                existing_norms = {norm_text(s["text"]) or s["text"].lower() for s in steps_list}
                for ns in added_steps:
                    nn = norm_text(ns["text"]) or ns["text"].lower()
                    if nn not in existing_norms and len(steps_list) < MAX_STEPS:
                        existing_norms.add(nn)
                        steps_list.append(ns)
            new_artifact = _append_artifact(target.get("artifact") or "", append_raw, MAX_ARTIFACT_CHARS)
            final_title = target["title"]
            new_status = "done" if finished else "active"
            if new_status == "active" and target.get("status") != "active":
                self._enforce_active_cap(iid, MAX_ACTIVE_PROJECTS - 1, t, exclude_id=pid)
            new_shared = 0 if finished else int(target.get("shared", 2))
            completed_ts = t if finished else target.get("completed")
            self.store.run(
                "UPDATE creative_projects SET steps=?, artifact=?, status=?, shared=?, "
                "updated=?, completed=? WHERE id=? AND instance_id=?",
                json.dumps(steps_list, ensure_ascii=False),
                new_artifact, new_status, new_shared, t, completed_ts, pid, iid,
            )

        self._bump_creative_count(iid, t)

        ws = self._resolve_workspace(mind)
        if ws is not None and callable(getattr(ws, "put", None)):
            note_txt = ws_note or (
                f"закончила творческий проект «{final_title}»"
                if finished
                else f"продвинула проект «{final_title}»"
            )
            try:
                ws.put(
                    iid,
                    "creative",
                    f"proj:{pid}",
                    note_txt[:200],
                    salience=0.68 if finished else 0.46,
                    ttl_sec=8 * 3600,
                    now=t,
                )
            except Exception:
                log.debug("не удалось записать заметку творческого проекта в workspace", exc_info=True)

        updated = self.get(iid, pid)
        if updated is None:
            return None
        updated["mode"] = mode
        updated["finished"] = finished
        updated["workspace_note"] = ws_note
        return updated

    async def step(
        self,
        iid: int,
        mind: Any,
        project_id: int | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Алиас контракта `CreativeStudioProto.step` -> `advance_project`."""
        return await self.advance_project(
            iid, mind, now=now, project_id=project_id, force=force,
        )

    def render_prompt(self, iid: int, max_chars: int = 240) -> str:
        """Компактный блок текущих творческих проектов для системного промпта."""
        budget = max(0, int(max_chars))
        if budget < 40:
            return ""
        active = self.list_all(iid, status="active", limit=MAX_ACTIVE_PROJECTS)
        done_recent = self.store.all(
            "SELECT * FROM creative_projects WHERE instance_id=? AND status='done' AND shared=0 "
            "ORDER BY completed DESC, id DESC LIMIT 1",
            iid,
        )
        items = active + [self._row_to_dict(r) for r in done_recent]
        if not items:
            return ""

        header = "ТВОИ ТВОРЧЕСКИЕ ПРОЕКТЫ:"
        lines = [header]
        used = len(header)
        for p in items:
            k_ru = _KIND_LABELS_RU.get(p["kind"], p["kind"])
            steps = p.get("steps") or []
            done_n = sum(1 for s in steps if s.get("done"))
            if p["status"] == "done":
                prog = "готово"
            elif steps:
                prog = f"{done_n}/{len(steps)} шагов"
            else:
                prog = "в работе"
            line = f"- «{p['title'][:70]}» ({k_ru}, {prog})"
            add = 1 + len(line)
            if used + add <= budget:
                lines.append(line)
                used += add
            else:
                avail = budget - used - 1
                if avail >= 24 and len(lines) == 1:
                    lines.append(line[: avail - 1].rstrip() + "…")
                break
        if len(lines) <= 1:
            return ""
        text = "\n".join(lines)
        if len(text) > budget:
            text = text[: budget - 1].rstrip() + "…"
        return text
