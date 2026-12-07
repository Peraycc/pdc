"""SafeSandbox: строго безопасный pure-Python AST-интерпретатор для точных расчётов Пур.

НЕ использует `eval`, `exec`, `compile`, `import`, `open`, `getattr`/`setattr`/`vars`/`dir`
и полностью блокирует доступ к любым атрибутам с `_` (включая `__class__`, `__subclasses__`,
`__builtins__`, `__globals__`) как на этапе статической валидации AST (`validate_ast`),
так и во время пошагового исполнения (`run` / `evaluate`).

Жёсткие лимиты безопасности:
- `MAX_CODE_LEN = 2000` символов исходного кода;
- `MAX_STEPS = 2000` вычислений узлов AST;
- `MAX_LOOP_ITERS = 5000` итераций циклов/генераторов;
- `MAX_POW_EXP = 1000`, `MAX_INT_BITS = 4096` (защита от `10**1000000` и раздувания int);
- `MAX_STR_LEN = 4000`, `MAX_COLL_LEN = 2000`, `MAX_RANGE_LEN = 10000`, `MAX_CALL_DEPTH = 20`;
- проверка wall-clock таймаута (`timeout_sec`, по умолчанию 0.5 с) на каждом шаге AST.
"""
from __future__ import annotations

import ast
import math
import re
import statistics
import time
from collections.abc import Iterable
from typing import Any

MAX_STEPS = 2000
MAX_LOOP_ITERS = 5000
MAX_POW_EXP = 1000
MAX_STR_LEN = 4000
MAX_COLL_LEN = 2000
MAX_CODE_LEN = 2000
MAX_RANGE_LEN = 10000
MAX_CALL_DEPTH = 20
MAX_AST_DEPTH = 40
MAX_AST_NODES = 600
MAX_INT_BITS = 4096
MAX_FACTORIAL_N = 100

_SAFE_FMT_SPEC_RE = re.compile(r"^[<>^=]?(?:[+\- ])?0?(?:\d{1,2})?(?:[_,])?(?:\.\d{1,2})?[bcdeEfFgGnosxX%]?$")

PHYSICS_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
    "c": 299792458.0,
    "g": 9.80665,
    "k_B": 1.380649e-23,
    "h_planck": 6.62607015e-34,
    "e_charge": 1.602176634e-19,
}

FORBIDDEN_NAMES: frozenset[str] = frozenset({
    "eval",
    "exec",
    "compile",
    "open",
    "input",
    "__import__",
    "__builtins__",
    "__loader__",
    "__spec__",
    "__name__",
    "__file__",
    "__doc__",
    "getattr",
    "setattr",
    "delattr",
    "hasattr",
    "globals",
    "locals",
    "vars",
    "dir",
    "type",
    "object",
    "super",
    "breakpoint",
    "help",
    "exit",
    "quit",
    "memoryview",
    "bytearray",
    "bytes",
    "classmethod",
    "staticmethod",
    "property",
    "os",
    "sys",
    "subprocess",
    "shutil",
    "pathlib",
    "socket",
    "builtins",
})

_FORBIDDEN_NODE_REASONS: dict[type[ast.AST], str] = {
    ast.Import: "оператор import запрещён",
    ast.ImportFrom: "оператор from ... import запрещён",
    ast.ClassDef: "объявление class запрещено",
    ast.AsyncFunctionDef: "async def запрещён",
    ast.AsyncFor: "async for запрещён",
    ast.AsyncWith: "async with запрещён",
    ast.Await: "await запрещён",
    ast.Global: "global запрещён",
    ast.Nonlocal: "nonlocal запрещён",
    ast.Delete: "del запрещён",
    ast.With: "with запрещён",
    ast.withitem: "with запрещён",
    ast.Try: "try/except запрещён",
    ast.ExceptHandler: "try/except запрещён",
    ast.Raise: "raise запрещён",
    ast.Yield: "yield запрещён",
    ast.YieldFrom: "yield from запрещён",
    ast.Assert: "assert запрещён",
}
if hasattr(ast, "TryStar"):
    _FORBIDDEN_NODE_REASONS[ast.TryStar] = "try/except* запрещён"
if hasattr(ast, "Match"):
    _FORBIDDEN_NODE_REASONS[ast.Match] = "match/case запрещён"

_ALLOWED_NODES: tuple[type[ast.AST], ...] = (
    ast.Module,
    ast.Expr,
    ast.Assign,
    ast.AugAssign,
    ast.AnnAssign,
    ast.If,
    ast.For,
    ast.While,
    ast.Pass,
    ast.Break,
    ast.Continue,
    ast.Return,
    ast.FunctionDef,
    ast.arguments,
    ast.arg,
    ast.Lambda,
    ast.IfExp,
    ast.BoolOp,
    ast.UnaryOp,
    ast.BinOp,
    ast.Compare,
    ast.Call,
    ast.keyword,
    ast.Attribute,
    ast.Subscript,
    ast.Slice,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Set,
    ast.Constant,
    ast.Name,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.comprehension,
    ast.Load,
    ast.Store,
    ast.And,
    ast.Or,
    ast.Not,
    ast.UAdd,
    ast.USub,
    ast.Invert,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.BitOr,
    ast.BitXor,
    ast.BitAnd,
    ast.LShift,
    ast.RShift,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.Is,
    ast.IsNot,
    ast.In,
    ast.NotIn,
)


class SandboxError(Exception):
    """Базовая ошибка безопасной песочницы."""


class SandboxSecurityError(SandboxError):
    """Запрещённая операция или попытка выхода из песочницы."""


class SandboxLimitError(SandboxError):
    """Превышен лимит шагов, памяти, степени, длины или времени."""


class _BreakSignal(Exception):
    pass


class _ContinueSignal(Exception):
    pass


class _ReturnSignal(Exception):
    def __init__(self, value: Any):
        self.value = value


class _SafeNamespace:
    """Изолированный read-only словарь функций/констант (например, math / statistics)."""

    __slots__ = ("_name", "_members")

    def __init__(self, name: str, members: dict[str, Any]):
        self._name = name
        self._members = dict(members)

    def lookup(self, attr: str) -> Any:
        if attr.startswith("_") or attr not in self._members:
            raise SandboxSecurityError(f"атрибут '{self._name}.{attr}' запрещён")
        return self._members[attr]

    def __repr__(self) -> str:
        return f"<sandbox:{self._name}>"


class _SandboxFunction:
    """Функция, объявленная внутри песочницы (`def` или `lambda`)."""

    __slots__ = ("name", "params", "defaults", "body", "is_expr", "closure_env")

    def __init__(
        self,
        name: str,
        params: list[str],
        defaults: list[Any],
        body: Any,
        is_expr: bool,
        closure_env: dict[str, Any],
    ):
        self.name = name
        self.params = params
        self.defaults = defaults
        self.body = body
        self.is_expr = is_expr
        self.closure_env = closure_env

    def __repr__(self) -> str:
        return f"<fn {self.name}>"


def _check_int_bits(val: int) -> int:
    if not isinstance(val, bool) and val.bit_length() > MAX_INT_BITS:
        raise SandboxLimitError(f"целое число превышает лимит {MAX_INT_BITS} бит")
    return val


def _check_value_bounds(val: Any) -> Any:
    if isinstance(val, bool) or val is None:
        return val
    if isinstance(val, int):
        return _check_int_bits(val)
    if isinstance(val, float):
        if math.isinf(val):
            raise SandboxLimitError("переполнение числа с плавающей точкой")
        return val
    if isinstance(val, str):
        if len(val) > MAX_STR_LEN:
            raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
        return val
    if isinstance(val, (list, tuple, set, dict)):
        if len(val) > MAX_COLL_LEN:
            raise SandboxLimitError(f"коллекция превышает лимит {MAX_COLL_LEN} элементов")
        return val
    return val


def _safe_pow(base: Any, exp: Any, mod: Any = None) -> Any:
    if isinstance(base, bool):
        base = int(base)
    if isinstance(exp, bool):
        exp = int(exp)
    if not isinstance(base, (int, float)) or not isinstance(exp, (int, float)):
        raise SandboxError("возведение в степень поддерживается только для чисел")
    if abs(exp) > MAX_POW_EXP:
        raise SandboxLimitError(f"степень {exp} превышает лимит {MAX_POW_EXP}")

    if mod is not None:
        if not (isinstance(base, int) and isinstance(exp, int) and isinstance(mod, int)) or isinstance(mod, bool):
            raise SandboxError("pow с модулем требует целые числа")
        if mod == 0:
            raise SandboxError("деление на ноль в pow")
        _check_int_bits(base)
        _check_int_bits(mod)
        return _check_int_bits(pow(base, exp, mod))

    if exp > 0 and abs(base) > 1:
        if isinstance(base, int):
            est_bits = base.bit_length() * float(exp)
            if est_bits > MAX_INT_BITS:
                raise SandboxLimitError("результат возведения в степень слишком велик")
        else:
            try:
                est_log10 = float(exp) * math.log10(abs(float(base)))
            except (ValueError, OverflowError):
                raise SandboxLimitError("переполнение при возведении в степень") from None
            if est_log10 > 300.0:
                raise SandboxLimitError("переполнение при возведении в степень")

    try:
        res = base ** exp
    except OverflowError:
        raise SandboxLimitError("переполнение при возведении в степень") from None
    except ZeroDivisionError:
        raise SandboxError("деление на ноль") from None
    return _check_value_bounds(res)


def _format_value(val: Any) -> str:
    if isinstance(val, bool) or val is None:
        return repr(val)
    if isinstance(val, float):
        if math.isnan(val):
            return "nan"
        if val.is_integer() and abs(val) < 1e15:
            return str(val)
        return f"{val:.12g}"
    if isinstance(val, str):
        return val[:MAX_STR_LEN]
    txt = repr(val)
    if len(txt) > MAX_STR_LEN:
        return txt[: MAX_STR_LEN - 1] + "…"
    return txt


class _ASTExecutor:
    """Пошаговый интерпретатор валидированного AST."""

    def __init__(self, timeout_sec: float = 0.5):
        clamped_t = max(0.02, min(5.0, float(timeout_sec)))
        self.deadline = time.monotonic() + clamped_t
        self.steps = 0
        self.loop_iters = 0
        self.call_depth = 0
        self.output_lines: list[str] = []
        self.output_chars = 0
        self._allowed_callables: set[int] = set()
        self.globals: dict[str, Any] = self._build_env()

    def _register(self, fn: Any) -> Any:
        self._allowed_callables.add(id(fn))
        return fn

    def _step(self) -> None:
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise SandboxLimitError(f"превышен лимит шагов вычисления ({MAX_STEPS})")
        if time.monotonic() > self.deadline:
            raise SandboxLimitError("превышен лимит времени выполнения")

    def _tick_loop(self) -> None:
        self.loop_iters += 1
        if self.loop_iters > MAX_LOOP_ITERS:
            raise SandboxLimitError(f"превышен лимит итераций цикла ({MAX_LOOP_ITERS})")
        self._step()

    def _materialize_iter(self, obj: Any, max_len: int = MAX_COLL_LEN) -> list[Any]:
        if isinstance(obj, range):
            if len(obj) > max_len:
                raise SandboxLimitError(f"диапазон превышает лимит {max_len}")
            return list(obj)
        if not isinstance(obj, (list, tuple, set, dict, str, range)):
            if not isinstance(obj, Iterable):
                raise SandboxError(f"объект типа {type(obj).__name__} не итерируемый")
        out: list[Any] = []
        for item in obj:
            self._tick_loop()
            if len(out) >= max_len:
                raise SandboxLimitError(f"коллекция превышает лимит {max_len} элементов")
            out.append(item)
        return out

    def _invoke_callable(self, fn: Any, args: list[Any], kwargs: dict[str, Any]) -> Any:
        if isinstance(fn, _SandboxFunction):
            return self._call_sandbox_fn(fn, args, kwargs)
        if id(fn) in self._allowed_callables:
            return _check_value_bounds(fn(*args, **kwargs))
        raise SandboxSecurityError("вызов данного объекта запрещён")

    def _build_env(self) -> dict[str, Any]:
        def _safe_range(*args: Any) -> range:
            if not (1 <= len(args) <= 3):
                raise SandboxError("range принимает от 1 до 3 целых аргументов")
            int_args: list[int] = []
            for a in args:
                if not isinstance(a, int) or isinstance(a, bool):
                    raise SandboxError("range принимает только целые числа")
                _check_int_bits(a)
                int_args.append(a)
            r = range(*int_args)
            if len(r) > MAX_RANGE_LEN:
                raise SandboxLimitError(f"range({len(r)}) превышает лимит {MAX_RANGE_LEN}")
            return r

        def _safe_print(*args: Any, sep: str = " ", end: str = "\n") -> None:
            if not isinstance(sep, str) or not isinstance(end, str):
                raise SandboxError("sep и end в print должны быть строками")
            chunk = sep.join(_format_value(a) for a in args) + end
            if self.output_chars + len(chunk) > MAX_STR_LEN:
                avail = max(0, MAX_STR_LEN - self.output_chars)
                if avail > 0:
                    self.output_lines.append(chunk[:avail])
                    self.output_chars += avail
                raise SandboxLimitError(f"вывод print превышает лимит {MAX_STR_LEN} символов")
            self.output_lines.append(chunk)
            self.output_chars += len(chunk)

        def _safe_factorial(n: Any) -> int:
            if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                raise SandboxError("factorial принимает неотрицательное целое число")
            if n > MAX_FACTORIAL_N:
                raise SandboxLimitError(f"factorial ограничен n <= {MAX_FACTORIAL_N}")
            return math.factorial(n)

        def _safe_str(x: Any = "") -> str:
            s = _format_value(x) if not isinstance(x, str) else x
            if len(s) > MAX_STR_LEN:
                raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
            return s

        def _safe_int(x: Any = 0, base: Any = None) -> int:
            if base is not None:
                if not isinstance(x, str) or not isinstance(base, int) or isinstance(base, bool):
                    raise SandboxError("int(s, base) требует строку и целое основание")
                if len(x) > 512:
                    raise SandboxLimitError("слишком длинная строка для int()")
                return _check_int_bits(int(x, base))
            if isinstance(x, str) and len(x) > 512:
                raise SandboxLimitError("слишком длинная строка для int()")
            return _check_int_bits(int(x))

        def _safe_float(x: Any = 0.0) -> float:
            val = float(x)
            if math.isinf(val):
                raise SandboxLimitError("переполнение float")
            return val

        def _safe_list(x: Any = ()) -> list[Any]:
            return self._materialize_iter(x, MAX_COLL_LEN)

        def _safe_tuple(x: Any = ()) -> tuple[Any, ...]:
            return tuple(self._materialize_iter(x, MAX_COLL_LEN))

        def _safe_set(x: Any = ()) -> set[Any]:
            return set(self._materialize_iter(x, MAX_COLL_LEN))

        def _safe_dict(*args: Any, **kwargs: Any) -> dict[Any, Any]:
            if len(args) > 1:
                raise SandboxError("dict принимает не более одного позиционного аргумента")
            out: dict[Any, Any] = {}
            if args:
                src = args[0]
                if isinstance(src, dict):
                    if len(src) > MAX_COLL_LEN:
                        raise SandboxLimitError(f"словарь превышает лимит {MAX_COLL_LEN}")
                    out.update(src)
                else:
                    pairs = self._materialize_iter(src, MAX_COLL_LEN)
                    for item in pairs:
                        if not isinstance(item, (list, tuple)) or len(item) != 2:
                            raise SandboxError("dict требует пары (ключ, значение)")
                        out[item[0]] = item[1]
            out.update(kwargs)
            if len(out) > MAX_COLL_LEN:
                raise SandboxLimitError(f"словарь превышает лимит {MAX_COLL_LEN}")
            return out

        def _safe_sorted(iterable: Any, *, key: Any = None, reverse: bool = False) -> list[Any]:
            items = self._materialize_iter(iterable, MAX_COLL_LEN)
            if key is None:
                return sorted(items, reverse=bool(reverse))
            return sorted(items, key=lambda it: self._invoke_callable(key, [it], {}), reverse=bool(reverse))

        def _safe_reversed(seq: Any) -> list[Any]:
            items = self._materialize_iter(seq, MAX_COLL_LEN)
            items.reverse()
            return items

        def _safe_enumerate(iterable: Any, start: int = 0) -> list[tuple[int, Any]]:
            if not isinstance(start, int) or isinstance(start, bool):
                raise SandboxError("start в enumerate должен быть целым числом")
            items = self._materialize_iter(iterable, MAX_COLL_LEN)
            return list(enumerate(items, start=start))

        def _safe_zip(*iterables: Any) -> list[tuple[Any, ...]]:
            if not iterables:
                return []
            mat = [self._materialize_iter(it, MAX_COLL_LEN) for it in iterables]
            return list(zip(*mat))

        def _safe_sum(iterable: Any, start: Any = 0) -> Any:
            items = self._materialize_iter(iterable, MAX_COLL_LEN)
            acc = start
            for it in items:
                acc = self._binop(ast.Add(), acc, it)
            return acc

        def _safe_minmax(is_max: bool):
            def _fn(*args: Any, key: Any = None) -> Any:
                if not args:
                    raise SandboxError("min/max требует хотя бы один аргумент")
                items = self._materialize_iter(args[0], MAX_COLL_LEN) if len(args) == 1 else list(args)
                if not items:
                    raise SandboxError("min/max: пустая последовательность")
                if key is None:
                    return max(items) if is_max else min(items)
                if is_max:
                    return max(items, key=lambda it: self._invoke_callable(key, [it], {}))
                return min(items, key=lambda it: self._invoke_callable(key, [it], {}))
            return _fn

        def _safe_any(iterable: Any) -> bool:
            return any(self._materialize_iter(iterable, MAX_COLL_LEN))

        def _safe_all(iterable: Any) -> bool:
            return all(self._materialize_iter(iterable, MAX_COLL_LEN))

        def _safe_mean(data: Any) -> float:
            items = self._materialize_iter(data, MAX_COLL_LEN)
            return statistics.mean(items)

        def _safe_median(data: Any) -> Any:
            items = self._materialize_iter(data, MAX_COLL_LEN)
            return statistics.median(items)

        def _safe_stdev(data: Any) -> float:
            items = self._materialize_iter(data, MAX_COLL_LEN)
            return statistics.stdev(items)

        math_funcs: dict[str, Any] = {
            "sqrt": self._register(math.sqrt),
            "sin": self._register(math.sin),
            "cos": self._register(math.cos),
            "tan": self._register(math.tan),
            "asin": self._register(math.asin),
            "acos": self._register(math.acos),
            "atan": self._register(math.atan),
            "atan2": self._register(math.atan2),
            "log": self._register(math.log),
            "log10": self._register(math.log10),
            "log2": self._register(math.log2),
            "exp": self._register(math.exp),
            "floor": self._register(math.floor),
            "ceil": self._register(math.ceil),
            "factorial": self._register(_safe_factorial),
            "gcd": self._register(math.gcd),
            "lcm": self._register(math.lcm),
            "hypot": self._register(math.hypot),
            "degrees": self._register(math.degrees),
            "radians": self._register(math.radians),
            "pi": math.pi,
            "e": math.e,
            "tau": math.tau,
        }

        stat_funcs: dict[str, Any] = {
            "mean": self._register(_safe_mean),
            "median": self._register(_safe_median),
            "stdev": self._register(_safe_stdev),
        }

        env: dict[str, Any] = {
            "abs": self._register(abs),
            "round": self._register(round),
            "min": self._register(_safe_minmax(False)),
            "max": self._register(_safe_minmax(True)),
            "sum": self._register(_safe_sum),
            "len": self._register(len),
            "sorted": self._register(_safe_sorted),
            "reversed": self._register(_safe_reversed),
            "enumerate": self._register(_safe_enumerate),
            "zip": self._register(_safe_zip),
            "range": self._register(_safe_range),
            "int": self._register(_safe_int),
            "float": self._register(_safe_float),
            "bool": self._register(bool),
            "str": self._register(_safe_str),
            "list": self._register(_safe_list),
            "tuple": self._register(_safe_tuple),
            "dict": self._register(_safe_dict),
            "set": self._register(_safe_set),
            "pow": self._register(_safe_pow),
            "print": self._register(_safe_print),
            "any": self._register(_safe_any),
            "all": self._register(_safe_all),
            "math": _SafeNamespace("math", math_funcs),
            "statistics": _SafeNamespace("statistics", stat_funcs),
        }
        env.update(math_funcs)
        env.update(stat_funcs)
        env.update(PHYSICS_CONSTANTS)
        return env

    def _safe_method(self, obj: Any, attr: str) -> Any:
        if attr.startswith("_"):
            raise SandboxSecurityError(f"доступ к атрибуту '{attr}' запрещён")
        if isinstance(obj, _SafeNamespace):
            return obj.lookup(attr)

        if isinstance(obj, list):
            if attr == "append":
                def _append(x: Any) -> None:
                    if len(obj) >= MAX_COLL_LEN:
                        raise SandboxLimitError(f"список превышает лимит {MAX_COLL_LEN}")
                    obj.append(x)
                return self._register(_append)
            if attr == "extend":
                def _extend(xs: Any) -> None:
                    items = self._materialize_iter(xs, MAX_COLL_LEN)
                    if len(obj) + len(items) > MAX_COLL_LEN:
                        raise SandboxLimitError(f"список превышает лимит {MAX_COLL_LEN}")
                    obj.extend(items)
                return self._register(_extend)
            if attr == "sort":
                def _sort(*, key: Any = None, reverse: bool = False) -> None:
                    if key is None:
                        obj.sort(reverse=bool(reverse))
                    else:
                        obj.sort(key=lambda it: self._invoke_callable(key, [it], {}), reverse=bool(reverse))
                return self._register(_sort)
            if attr in ("pop", "count", "index", "copy", "reverse", "clear"):
                return self._register(getattr(obj, attr))

        elif isinstance(obj, dict):
            if attr == "keys":
                return self._register(lambda: list(obj.keys()))
            if attr == "values":
                return self._register(lambda: list(obj.values()))
            if attr == "items":
                return self._register(lambda: list(obj.items()))
            if attr == "update":
                def _update(other: Any) -> None:
                    if not isinstance(other, dict):
                        raise SandboxError("dict.update требует словарь")
                    if len(obj) + len(other) > MAX_COLL_LEN:
                        raise SandboxLimitError(f"словарь превышает лимит {MAX_COLL_LEN}")
                    obj.update(other)
                return self._register(_update)
            if attr in ("get", "copy", "pop", "clear"):
                return self._register(getattr(obj, attr))

        elif isinstance(obj, str):
            if attr == "join":
                def _join(iterable: Any) -> str:
                    parts = [str(p) for p in self._materialize_iter(iterable, MAX_COLL_LEN)]
                    total = sum(len(p) for p in parts) + len(obj) * max(0, len(parts) - 1)
                    if total > MAX_STR_LEN:
                        raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
                    return obj.join(parts)
                return self._register(_join)
            if attr == "replace":
                def _replace(old: str, new: str, count: int = -1) -> str:
                    if not isinstance(old, str) or not isinstance(new, str):
                        raise SandboxError("str.replace требует строки")
                    if not isinstance(count, int) or isinstance(count, bool):
                        raise SandboxError("count в str.replace должен быть целым числом")
                    if old == "":
                        est = len(obj) + (len(obj) + 1) * len(new)
                    else:
                        occ = obj.count(old)
                        if count >= 0:
                            occ = min(occ, count)
                        est = len(obj) + occ * (len(new) - len(old))
                    if est > MAX_STR_LEN:
                        raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
                    res = obj.replace(old, new) if count == -1 else obj.replace(old, new, count)
                    if len(res) > MAX_STR_LEN:
                        raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
                    return res
                return self._register(_replace)
            if attr in (
                "lower", "upper", "strip", "lstrip", "rstrip",
                "split", "rsplit", "startswith", "endswith",
                "find", "count", "title", "capitalize",
            ):
                return self._register(getattr(obj, attr))

        elif isinstance(obj, set):
            if attr == "add":
                def _add(x: Any) -> None:
                    if len(obj) >= MAX_COLL_LEN:
                        raise SandboxLimitError(f"множество превышает лимит {MAX_COLL_LEN}")
                    obj.add(x)
                return self._register(_add)
            if attr in ("remove", "discard", "union", "intersection", "difference", "copy"):
                return self._register(getattr(obj, attr))

        elif isinstance(obj, tuple):
            if attr in ("count", "index"):
                return self._register(getattr(obj, attr))

        raise SandboxSecurityError(f"метод/атрибут '{attr}' для типа {type(obj).__name__} запрещён")

    def _call_sandbox_fn(
        self,
        fn: _SandboxFunction,
        args: list[Any],
        kwargs: dict[str, Any],
    ) -> Any:
        if self.call_depth >= MAX_CALL_DEPTH:
            raise SandboxLimitError(f"превышена глубина рекурсии ({MAX_CALL_DEPTH})")
        local_env = dict(fn.closure_env)
        n_params = len(fn.params)
        n_defaults = len(fn.defaults)
        first_default = n_params - n_defaults

        if len(args) > n_params:
            raise SandboxError(f"{fn.name}() принимает не более {n_params} аргументов")

        bound: dict[str, Any] = {}
        for i, val in enumerate(args):
            bound[fn.params[i]] = val
        for k, v in kwargs.items():
            if k not in fn.params:
                raise SandboxError(f"{fn.name}() получил неизвестный аргумент '{k}'")
            if k in bound:
                raise SandboxError(f"{fn.name}() получил дублирующийся аргумент '{k}'")
            bound[k] = v
        for i, p in enumerate(fn.params):
            if p not in bound:
                if i >= first_default:
                    bound[p] = fn.defaults[i - first_default]
                else:
                    raise SandboxError(f"{fn.name}() не хватает обязательного аргумента '{p}'")

        local_env.update(bound)
        self.call_depth += 1
        try:
            if fn.is_expr:
                return self._eval(fn.body, local_env)
            try:
                for stmt in fn.body:
                    self._exec_stmt(stmt, local_env)
            except _ReturnSignal as ret:
                return ret.value
            return None
        finally:
            self.call_depth -= 1

    def _binop(self, op: ast.operator, left: Any, right: Any) -> Any:
        if isinstance(op, ast.Pow):
            return _safe_pow(left, right)
        if isinstance(op, ast.LShift):
            if not isinstance(left, int) or not isinstance(right, int):
                raise SandboxError("сдвиг << требует целые числа")
            if right < 0 or right > 1000:
                raise SandboxLimitError("сдвиг << вне допустимого диапазона 0..1000")
            if left != 0 and left.bit_length() + right > MAX_INT_BITS:
                raise SandboxLimitError("результат сдвига превышает лимит разрядности")
            return _check_int_bits(left << right)
        if isinstance(op, ast.RShift):
            if not isinstance(left, int) or not isinstance(right, int) or right < 0:
                raise SandboxError("сдвиг >> требует неотрицательные целые числа")
            return left >> right
        if isinstance(op, ast.Mult):
            if isinstance(left, str) and isinstance(right, int):
                if right > 0 and len(left) * right > MAX_STR_LEN:
                    raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
            elif isinstance(right, str) and isinstance(left, int):
                if left > 0 and len(right) * left > MAX_STR_LEN:
                    raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
            elif isinstance(left, (list, tuple)) and isinstance(right, int):
                if right > 0 and len(left) * right > MAX_COLL_LEN:
                    raise SandboxLimitError(f"коллекция превышает лимит {MAX_COLL_LEN}")
            elif isinstance(right, (list, tuple)) and isinstance(left, int):
                if left > 0 and len(right) * left > MAX_COLL_LEN:
                    raise SandboxLimitError(f"коллекция превышает лимит {MAX_COLL_LEN}")
            return _check_value_bounds(left * right)
        if isinstance(op, ast.Add):
            if isinstance(left, str) and isinstance(right, str):
                if len(left) + len(right) > MAX_STR_LEN:
                    raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
            elif isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
                if len(left) + len(right) > MAX_COLL_LEN:
                    raise SandboxLimitError(f"коллекция превышает лимит {MAX_COLL_LEN}")
            return _check_value_bounds(left + right)
        if isinstance(op, ast.Sub):
            return _check_value_bounds(left - right)
        if isinstance(op, ast.Div):
            return _check_value_bounds(left / right)
        if isinstance(op, ast.FloorDiv):
            return _check_value_bounds(left // right)
        if isinstance(op, ast.Mod):
            return _check_value_bounds(left % right)
        if isinstance(op, ast.BitOr):
            res = left | right
            return _check_value_bounds(res)
        if isinstance(op, ast.BitAnd):
            res = left & right
            return _check_value_bounds(res)
        if isinstance(op, ast.BitXor):
            res = left ^ right
            return _check_value_bounds(res)
        raise SandboxSecurityError(f"оператор {type(op).__name__} не поддерживается")

    def _assign_target(self, target: ast.AST, value: Any, env: dict[str, Any]) -> None:
        if isinstance(target, ast.Name):
            if target.id.startswith("__") or (target.id.startswith("_") and target.id != "_") or target.id in FORBIDDEN_NAMES:
                raise SandboxSecurityError(f"имя переменной '{target.id}' запрещено")
            env[target.id] = value
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            items = self._materialize_iter(value, MAX_COLL_LEN)
            if len(items) != len(target.elts):
                raise SandboxError(f"нельзя распаковать {len(items)} значений в {len(target.elts)} переменных")
            for elt, v in zip(target.elts, items):
                self._assign_target(elt, v, env)
            return
        if isinstance(target, ast.Subscript):
            container = self._eval(target.value, env)
            key = self._eval_slice_or_index(target.slice, env)
            if isinstance(container, list):
                container[key] = value
                _check_value_bounds(container)
                return
            if isinstance(container, dict):
                if key not in container and len(container) >= MAX_COLL_LEN:
                    raise SandboxLimitError(f"словарь превышает лимит {MAX_COLL_LEN}")
                container[key] = value
                return
            raise SandboxSecurityError(f"присваивание по индексу для {type(container).__name__} запрещено")
        raise SandboxSecurityError(f"цель присваивания {type(target).__name__} запрещена")

    def _eval_slice_or_index(self, node: ast.AST, env: dict[str, Any]) -> Any:
        if isinstance(node, ast.Slice):
            lo = self._eval(node.lower, env) if node.lower is not None else None
            hi = self._eval(node.upper, env) if node.upper is not None else None
            st = self._eval(node.step, env) if node.step is not None else None
            return slice(lo, hi, st)
        return self._eval(node, env)

    def _eval_comp(
        self,
        generators: list[ast.comprehension],
        env: dict[str, Any],
        emit: Any,
        idx: int = 0,
    ) -> None:
        if idx >= len(generators):
            emit(env)
            return
        gen = generators[idx]
        iterable = self._eval(gen.iter, env)
        for item in self._materialize_iter(iterable, MAX_COLL_LEN):
            self._tick_loop()
            child_env = dict(env)
            self._assign_target(gen.target, item, child_env)
            ok = True
            for cond in gen.ifs:
                if not self._eval(cond, child_env):
                    ok = False
                    break
            if ok:
                self._eval_comp(generators, child_env, emit, idx + 1)

    def _eval(self, node: ast.AST, env: dict[str, Any]) -> Any:
        self._step()

        if isinstance(node, ast.Constant):
            return _check_value_bounds(node.value)

        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            if node.id in self.globals:
                return self.globals[node.id]
            raise SandboxError(f"переменная '{node.id}' не определена")

        if isinstance(node, ast.BinOp):
            left = self._eval(node.left, env)
            right = self._eval(node.right, env)
            return self._binop(node.op, left, right)

        if isinstance(node, ast.UnaryOp):
            val = self._eval(node.operand, env)
            if isinstance(node.op, ast.UAdd):
                return +val
            if isinstance(node.op, ast.USub):
                return _check_value_bounds(-val)
            if isinstance(node.op, ast.Not):
                return not val
            if isinstance(node.op, ast.Invert):
                return _check_value_bounds(~val)
            raise SandboxSecurityError(f"унарный оператор {type(node.op).__name__} запрещён")

        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                val: Any = True
                for v in node.values:
                    val = self._eval(v, env)
                    if not val:
                        return val
                return val
            if isinstance(node.op, ast.Or):
                val = False
                for v in node.values:
                    val = self._eval(v, env)
                    if val:
                        return val
                return val

        if isinstance(node, ast.Compare):
            left = self._eval(node.left, env)
            for op, comp in zip(node.ops, node.comparators):
                right = self._eval(comp, env)
                if isinstance(op, ast.Eq):
                    ok = left == right
                elif isinstance(op, ast.NotEq):
                    ok = left != right
                elif isinstance(op, ast.Lt):
                    ok = left < right
                elif isinstance(op, ast.LtE):
                    ok = left <= right
                elif isinstance(op, ast.Gt):
                    ok = left > right
                elif isinstance(op, ast.GtE):
                    ok = left >= right
                elif isinstance(op, ast.Is):
                    ok = left is right
                elif isinstance(op, ast.IsNot):
                    ok = left is not right
                elif isinstance(op, ast.In):
                    ok = left in right
                elif isinstance(op, ast.NotIn):
                    ok = left not in right
                else:
                    raise SandboxSecurityError(f"сравнение {type(op).__name__} запрещено")
                if not ok:
                    return False
                left = right
            return True

        if isinstance(node, ast.IfExp):
            return self._eval(node.body, env) if self._eval(node.test, env) else self._eval(node.orelse, env)

        if isinstance(node, ast.List):
            if len(node.elts) > MAX_COLL_LEN:
                raise SandboxLimitError(f"список превышает лимит {MAX_COLL_LEN}")
            return [self._eval(e, env) for e in node.elts]

        if isinstance(node, ast.Tuple):
            if len(node.elts) > MAX_COLL_LEN:
                raise SandboxLimitError(f"кортеж превышает лимит {MAX_COLL_LEN}")
            return tuple(self._eval(e, env) for e in node.elts)

        if isinstance(node, ast.Set):
            if len(node.elts) > MAX_COLL_LEN:
                raise SandboxLimitError(f"множество превышает лимит {MAX_COLL_LEN}")
            return {self._eval(e, env) for e in node.elts}

        if isinstance(node, ast.Dict):
            if len(node.keys) > MAX_COLL_LEN:
                raise SandboxLimitError(f"словарь превышает лимит {MAX_COLL_LEN}")
            out: dict[Any, Any] = {}
            for k_node, v_node in zip(node.keys, node.values):
                if k_node is None:
                    unpacked = self._eval(v_node, env)
                    if not isinstance(unpacked, dict):
                        raise SandboxError("распаковка ** требует словарь")
                    if len(out) + len(unpacked) > MAX_COLL_LEN:
                        raise SandboxLimitError(f"словарь превышает лимит {MAX_COLL_LEN}")
                    out.update(unpacked)
                else:
                    out[self._eval(k_node, env)] = self._eval(v_node, env)
            return out

        if isinstance(node, ast.Subscript):
            obj = self._eval(node.value, env)
            if not isinstance(obj, (list, tuple, str, dict, range)):
                raise SandboxSecurityError(f"индексация для типа {type(obj).__name__} запрещена")
            key = self._eval_slice_or_index(node.slice, env)
            return _check_value_bounds(obj[key])

        if isinstance(node, ast.Attribute):
            obj = self._eval(node.value, env)
            return self._safe_method(obj, node.attr)

        if isinstance(node, ast.Call):
            fn = self._eval(node.func, env)
            args: list[Any] = []
            for a in node.args:
                if isinstance(a, ast.Starred):
                    args.extend(self._materialize_iter(self._eval(a.value, env), MAX_COLL_LEN))
                else:
                    args.append(self._eval(a, env))
            kwargs: dict[str, Any] = {}
            for kw in node.keywords:
                if kw.arg is None:
                    d = self._eval(kw.value, env)
                    if not isinstance(d, dict):
                        raise SandboxError("распаковка **kwargs требует словарь")
                    kwargs.update(d)
                else:
                    kwargs[kw.arg] = self._eval(kw.value, env)
            return self._invoke_callable(fn, args, kwargs)

        if isinstance(node, ast.Lambda):
            params = [a.arg for a in node.args.args]
            defaults = [self._eval(d, env) for d in node.args.defaults]
            return _SandboxFunction("<lambda>", params, defaults, node.body, True, dict(env))

        if isinstance(node, ast.ListComp):
            acc: list[Any] = []
            def _emit(e: dict[str, Any]) -> None:
                if len(acc) >= MAX_COLL_LEN:
                    raise SandboxLimitError(f"список превышает лимит {MAX_COLL_LEN}")
                acc.append(self._eval(node.elt, e))
            self._eval_comp(node.generators, env, _emit)
            return acc

        if isinstance(node, ast.SetComp):
            acc_s: set[Any] = set()
            def _emit_s(e: dict[str, Any]) -> None:
                if len(acc_s) >= MAX_COLL_LEN:
                    raise SandboxLimitError(f"множество превышает лимит {MAX_COLL_LEN}")
                acc_s.add(self._eval(node.elt, e))
            self._eval_comp(node.generators, env, _emit_s)
            return acc_s

        if isinstance(node, ast.DictComp):
            acc_d: dict[Any, Any] = {}
            def _emit_d(e: dict[str, Any]) -> None:
                if len(acc_d) >= MAX_COLL_LEN:
                    raise SandboxLimitError(f"словарь превышает лимит {MAX_COLL_LEN}")
                acc_d[self._eval(node.key, e)] = self._eval(node.value, e)
            self._eval_comp(node.generators, env, _emit_d)
            return acc_d

        if isinstance(node, ast.GeneratorExp):
            acc_g: list[Any] = []
            def _emit_g(e: dict[str, Any]) -> None:
                if len(acc_g) >= MAX_COLL_LEN:
                    raise SandboxLimitError(f"генератор превышает лимит {MAX_COLL_LEN}")
                acc_g.append(self._eval(node.elt, e))
            self._eval_comp(node.generators, env, _emit_g)
            return acc_g

        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            total = 0
            for v in node.values:
                piece = str(self._eval(v, env))
                total += len(piece)
                if total > MAX_STR_LEN:
                    raise SandboxLimitError(f"f-строка превышает лимит {MAX_STR_LEN} символов")
                parts.append(piece)
            return "".join(parts)

        if isinstance(node, ast.FormattedValue):
            val = self._eval(node.value, env)
            if node.format_spec is not None:
                spec = str(self._eval(node.format_spec, env))
                if not _SAFE_FMT_SPEC_RE.match(spec):
                    raise SandboxSecurityError(f"небезопасный формат '{spec}'")
                if not isinstance(val, (int, float, bool, str)):
                    raise SandboxError("форматирование поддерживается только для чисел и строк")
                formatted = format(val, spec)
            else:
                formatted = _format_value(val)
            if len(formatted) > MAX_STR_LEN:
                raise SandboxLimitError(f"строка превышает лимит {MAX_STR_LEN} символов")
            return formatted

        raise SandboxSecurityError(f"выражение {type(node).__name__} запрещено")

    def _exec_stmt(self, stmt: ast.AST, env: dict[str, Any]) -> tuple[bool, Any]:
        """Исполнить оператор. Возвращает `(has_expr_value, value)`."""
        self._step()

        if isinstance(stmt, ast.Pass):
            return False, None

        if isinstance(stmt, ast.Expr):
            val = self._eval(stmt.value, env)
            return True, val

        if isinstance(stmt, ast.Assign):
            val = self._eval(stmt.value, env)
            for tgt in stmt.targets:
                self._assign_target(tgt, val, env)
            return False, val

        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                val = self._eval(stmt.value, env)
                self._assign_target(stmt.target, val, env)
                return False, val
            return False, None

        if isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.target, ast.Name):
                cur = self._eval(stmt.target, env)
                rhs = self._eval(stmt.value, env)
                res = self._binop(stmt.op, cur, rhs)
                self._assign_target(stmt.target, res, env)
                return False, res
            if isinstance(stmt.target, ast.Subscript):
                container = self._eval(stmt.target.value, env)
                key = self._eval_slice_or_index(stmt.target.slice, env)
                if not isinstance(container, (list, dict)):
                    raise SandboxSecurityError("модификация по индексу запрещена")
                cur = container[key]
                rhs = self._eval(stmt.value, env)
                res = self._binop(stmt.op, cur, rhs)
                container[key] = res
                _check_value_bounds(container)
                return False, res
            raise SandboxSecurityError("неподдерживаемое составное присваивание")

        if isinstance(stmt, ast.If):
            branch = stmt.body if self._eval(stmt.test, env) else stmt.orelse
            has_v, last_v = False, None
            for s in branch:
                hv, lv = self._exec_stmt(s, env)
                if hv:
                    has_v, last_v = True, lv
            return has_v, last_v

        if isinstance(stmt, ast.For):
            iterable = self._eval(stmt.iter, env)
            items = self._materialize_iter(iterable, MAX_RANGE_LEN)
            broke = False
            has_v, last_v = False, None
            for item in items:
                self._tick_loop()
                self._assign_target(stmt.target, item, env)
                try:
                    for s in stmt.body:
                        hv, lv = self._exec_stmt(s, env)
                        if hv:
                            has_v, last_v = True, lv
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    broke = True
                    break
            if not broke and stmt.orelse:
                for s in stmt.orelse:
                    hv, lv = self._exec_stmt(s, env)
                    if hv:
                        has_v, last_v = True, lv
            return has_v, last_v

        if isinstance(stmt, ast.While):
            broke = False
            has_v, last_v = False, None
            while self._eval(stmt.test, env):
                self._tick_loop()
                try:
                    for s in stmt.body:
                        hv, lv = self._exec_stmt(s, env)
                        if hv:
                            has_v, last_v = True, lv
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    broke = True
                    break
            if not broke and stmt.orelse:
                for s in stmt.orelse:
                    hv, lv = self._exec_stmt(s, env)
                    if hv:
                        has_v, last_v = True, lv
            return has_v, last_v

        if isinstance(stmt, ast.Break):
            raise _BreakSignal()

        if isinstance(stmt, ast.Continue):
            raise _ContinueSignal()

        if isinstance(stmt, ast.Return):
            val = self._eval(stmt.value, env) if stmt.value is not None else None
            raise _ReturnSignal(val)

        if isinstance(stmt, ast.FunctionDef):
            params = [a.arg for a in stmt.args.args]
            defaults = [self._eval(d, env) for d in stmt.args.defaults]
            fn = _SandboxFunction(stmt.name, params, defaults, list(stmt.body), False, env)
            env[stmt.name] = fn
            return False, None

        raise SandboxSecurityError(f"оператор {type(stmt).__name__} запрещён")

    def execute(self, tree: ast.Module) -> tuple[bool, Any, Any]:
        env = self.globals
        has_expr = False
        last_expr: Any = None
        last_assigned: Any = None
        for stmt in tree.body:
            hv, val = self._exec_stmt(stmt, env)
            if hv:
                has_expr = True
                last_expr = val
            elif isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                last_assigned = val
        return has_expr, last_expr, last_assigned


class SafeSandbox:
    """Строго безопасный AST-вычислитель Python для точных расчётов."""

    def validate_ast(self, code: str) -> tuple[bool, str]:
        """Проверить исходный код и AST на безопасность без выполнения."""
        if not isinstance(code, str):
            return False, "код должен быть строкой"
        src = code.strip()
        if not src:
            return False, "пустой код"
        if len(src) > MAX_CODE_LEN:
            return False, f"код слишком длинный ({len(src)} > {MAX_CODE_LEN})"
        try:
            tree = ast.parse(src, mode="exec")
        except SyntaxError as e:
            return False, f"синтаксическая ошибка: {e.msg}"
        except (ValueError, RecursionError) as e:
            return False, f"ошибка разбора AST: {e}"

        node_count = 0
        stack: list[tuple[ast.AST, int]] = [(tree, 0)]
        while stack:
            node, depth = stack.pop()
            node_count += 1
            if node_count > MAX_AST_NODES:
                return False, f"слишком сложный код (> {MAX_AST_NODES} узлов AST)"
            if depth > MAX_AST_DEPTH:
                return False, f"слишком глубокая вложенность AST (> {MAX_AST_DEPTH})"

            ntype = type(node)
            if ntype in _FORBIDDEN_NODE_REASONS:
                return False, _FORBIDDEN_NODE_REASONS[ntype]
            if not isinstance(node, _ALLOWED_NODES):
                return False, f"запрещённая конструкция AST: {ntype.__name__}"

            if isinstance(node, ast.Attribute):
                if node.attr.startswith("_"):
                    return False, f"доступ к скрытому/dunder атрибуту '{node.attr}' запрещён"

            elif isinstance(node, ast.Name):
                if node.id.startswith("__") or (node.id.startswith("_") and node.id != "_"):
                    return False, f"доступ к имени '{node.id}' запрещён"
                if node.id in FORBIDDEN_NAMES:
                    return False, f"имя '{node.id}' запрещено в песочнице"

            elif isinstance(node, ast.FunctionDef):
                if node.name.startswith("_") or node.name in FORBIDDEN_NAMES:
                    return False, f"имя функции '{node.name}' запрещено"
                if node.decorator_list:
                    return False, "декораторы запрещены"
                if node.args.vararg or node.args.kwarg or node.args.kwonlyargs or node.args.posonlyargs:
                    return False, "сложные сигнатуры (*args/**kwargs/kwonly/posonly) запрещены"
                for a in node.args.args:
                    if a.arg.startswith("__") or (a.arg.startswith("_") and a.arg != "_") or a.arg in FORBIDDEN_NAMES:
                        return False, f"имя аргумента '{a.arg}' запрещено"

            elif isinstance(node, ast.Lambda):
                if node.args.vararg or node.args.kwarg or node.args.kwonlyargs or node.args.posonlyargs:
                    return False, "сложные сигнатуры в lambda запрещены"
                for a in node.args.args:
                    if a.arg.startswith("__") or (a.arg.startswith("_") and a.arg != "_") or a.arg in FORBIDDEN_NAMES:
                        return False, f"имя аргумента '{a.arg}' запрещено"

            elif isinstance(node, ast.Constant):
                v = node.value
                if not isinstance(v, (int, float, bool, str, type(None))):
                    return False, f"литерал типа {type(v).__name__} запрещён"
                if isinstance(v, str) and len(v) > MAX_STR_LEN:
                    return False, f"строковый литерал превышает {MAX_STR_LEN} символов"
                if isinstance(v, int) and not isinstance(v, bool) and v.bit_length() > MAX_INT_BITS:
                    return False, f"числовой литерал превышает {MAX_INT_BITS} бит"

            for child in ast.iter_child_nodes(node):
                stack.append((child, depth + 1))

        return True, ""

    def run(self, code: str, timeout_sec: float = 0.5) -> dict[str, Any]:
        """Безопасно выполнить Python-код в AST-песочнице."""
        ok_ast, err = self.validate_ast(code)
        if not ok_ast:
            return {"ok": False, "result": "", "output": "", "error": err, "steps": 0}

        tree = ast.parse(code.strip(), mode="exec")
        executor = _ASTExecutor(timeout_sec=timeout_sec)
        try:
            has_expr, last_expr, last_assigned = executor.execute(tree)
        except SandboxError as e:
            out_txt = "".join(executor.output_lines).rstrip("\n")
            return {
                "ok": False,
                "result": "",
                "output": out_txt,
                "error": str(e),
                "steps": executor.steps,
            }
        except RecursionError:
            return {
                "ok": False,
                "result": "",
                "output": "".join(executor.output_lines).rstrip("\n"),
                "error": f"превышена глубина рекурсии ({MAX_CALL_DEPTH})",
                "steps": executor.steps,
            }
        except (
            ZeroDivisionError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            OverflowError,
            ArithmeticError,
            statistics.StatisticsError,
        ) as e:
            out_txt = "".join(executor.output_lines).rstrip("\n")
            return {
                "ok": False,
                "result": "",
                "output": out_txt,
                "error": f"{type(e).__name__}: {e}",
                "steps": executor.steps,
            }
        except _ReturnSignal:
            return {
                "ok": False,
                "result": "",
                "output": "".join(executor.output_lines).rstrip("\n"),
                "error": "return вне функции запрещён",
                "steps": executor.steps,
            }
        except (_BreakSignal, _ContinueSignal):
            return {
                "ok": False,
                "result": "",
                "output": "".join(executor.output_lines).rstrip("\n"),
                "error": "break/continue вне цикла запрещён",
                "steps": executor.steps,
            }

        output = "".join(executor.output_lines).rstrip("\n")
        if has_expr and last_expr is not None:
            result = _format_value(last_expr)
        elif output:
            result = output
        elif last_assigned is not None:
            result = _format_value(last_assigned)
        else:
            result = ""

        return {
            "ok": True,
            "result": result,
            "output": output,
            "error": "",
            "steps": executor.steps,
        }

    def evaluate(self, code: str, timeout_sec: float = 1.5) -> dict[str, Any]:
        """Алиас контракта `SafeSandboxProto.evaluate` -> `run`."""
        return self.run(code, timeout_sec=timeout_sec)
