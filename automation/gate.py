"""Small, audited auto-release surface. Never import or eval an agent's Python."""

import ast
import math
from pathlib import Path
import random
import re

from .contracts import sha, encode

AGE = "afq/worker_age.expr"
TRACE = "afq/sim_store.py"
REVIEW = "evidence/system.json"
REVIEW_OBJECTIVE = (
    "按冻结证据独立核算全系统工程分、已证权重覆盖率及能力等级，核对模型准入、"
    "模拟交易、前瞻与双 Agent 运行。finding 写中文结论，actual 逐项列出证据和缺口，"
    "risks 给出优先级，acceptance 给出可执行的验证步骤。缺证据用 INSUFFICIENT。"
    "不把测试数量、数据库行数或运行次数作为投资业绩。此任务没有发布或交易权限。"
)
BASE = Path(__file__).resolve().parents[1]
ORIGINAL = "max(0, int(now - stamp))"
SUITES = {
    "afq/automation.py": "tests/test_automation.py",
    "afq/market.py": "tests/test_market.py",
    "afq/learning.py": "tests/test_learning_paths.py",
    "afq/strategy_engine.py": "tests/test_strategy_center.py",
    "afq/profit_metrics.py": "tests/test_profit.py",
    "afq/sim_runtime.py": "tests/test_simulation_v4.py",
    "afq/forward.py": "tests/test_paper12.py",
    "afq/validation.py": "tests/test_review.py",
}
RULES = {
    **{
        path: f"隔离回归 {suite} 出现可复现失败。核验 {path} 中的根因。限最小修复，原始回归必须全部通过，不改变风险限制、验收门槛或依赖。"
        for path, suite in SUITES.items()
    },
    AGE: (
        "工作台将未来的心跳误报为 0 秒。仅替换 worker_age.expr 的整条 Python 表达式。"
        "输入 now 和 stamp 均为有限秒数。stamp > now 返回 None，其余返回 int(now - stamp)。"
        "只可用 int、now、stamp、减法、比较、条件表达式和 None，不加注释、赋值或代码围栏。"
    ),
    TRACE: (
        "重放隔离模拟账户，逐项篡改 sim_events.occurred 或 event_key 后 reconcile 仍验证通过。"
        "限定在 reconcile 内以 save 的事件键规则校验这两列，覆盖 FILL 与非 FILL，异常抛 ValueError。"
        "不得改变其他账务逻辑。"
    ),
}


def material(path):
    if path not in RULES:
        raise ValueError("PROTECTED_PATH")
    return ORIGINAL if path == AGE else (BASE / path).read_text(encoding="utf8")


def candidate(path, source, edits, *, frozen=False):
    if (
        not edits
        or len(edits) > 6
        or path not in RULES
        or (not frozen and source != material(path))
    ):
        raise ValueError("INVALID_INPUT")
    result = source
    for edit in edits:
        before, after = edit["before"], edit["after"]
        if edit["path"] != path or not before or result.count(before) != 1:
            raise ValueError("UNBOUND_EDIT")
        result = result.replace(before, after, 1)
    if result == source:
        raise ValueError("NO_IMPROVEMENT")
    if path == AGE:
        result = result.strip()
        parse_rule(result)
    elif path in SUITES:
        original, tree = ast.parse(source), ast.parse(result)
        if len(result) > len(source) + 4096 or len(tree.body) != len(original.body):
            raise ValueError("UNEXPECTED_CODE")
        for before_fn, after_fn in zip(original.body, tree.body):
            if ast.dump(before_fn) == ast.dump(after_fn):
                continue
            if (
                not isinstance(before_fn, ast.FunctionDef)
                or not isinstance(after_fn, ast.FunctionDef)
                or before_fn.name != after_fn.name
                or ast.dump(before_fn.args) != ast.dump(after_fn.args)
                or before_fn.decorator_list
                or after_fn.decorator_list
            ):
                raise ValueError("PROTECTED_CHANGE")
            calls = {
                ast.dump(n.func) for n in ast.walk(before_fn) if isinstance(n, ast.Call)
            }
            for node in ast.walk(after_fn):
                if (
                    isinstance(
                        node,
                        (
                            ast.Import,
                            ast.ImportFrom,
                            ast.Global,
                            ast.Nonlocal,
                            ast.With,
                            ast.Try,
                        ),
                    )
                    or isinstance(node, ast.Call)
                    and ast.dump(node.func) not in calls
                    or isinstance(node, ast.Attribute)
                    and node.attr.startswith("__")
                ):
                    raise ValueError("UNSAFE_OPERATION")
        if any(
            re.search(
                r"(?i)pytest|holdout|__|subprocess|\.env|/tmp|unittest|mock|skiptest",
                e["after"],
            )
            for e in edits
        ):
            raise ValueError("PROTECTED_CHANGE")
    else:
        start = source.index("def reconcile(")
        end = source.index("\ndef feedback(", start)
        if (
            not result.startswith(source[:start])
            or not result.endswith(source[end:])
            or re.search(
                r"(?i)test|pytest|__|exec\s*\(|eval\s*\(|import |open\s*\(|except|subprocess|\.env|/tmp|holdout",
                " ".join(e["after"] for e in edits),
            )
        ):
            raise ValueError("PROTECTED_CHANGE")
        tree = ast.parse(result)
        old = ast.parse(source)
        if len(tree.body) != len(old.body):
            raise ValueError("UNEXPECTED_CODE")
        for x, y in zip(old.body, tree.body):
            if ast.dump(x) == ast.dump(y):
                continue
            if not (
                isinstance(x, ast.FunctionDef)
                and isinstance(y, ast.FunctionDef)
                and x.name == y.name == "reconcile"
            ):
                raise ValueError("PROTECTED_CHANGE")

            # Only additions to existing disjunctions or new raise-only guards.
            def guards(fn):
                return [
                    ast.dump(n)
                    for n in ast.walk(fn)
                    if isinstance(
                        n, (ast.Compare, ast.Raise, ast.Assign, ast.Return, ast.Call)
                    )
                ]

            if not set(guards(x)).issubset(guards(y)):
                raise ValueError("GUARD_REMOVED")
            for node in ast.walk(y):
                if isinstance(
                    node,
                    (
                        ast.Import,
                        ast.ImportFrom,
                        ast.Try,
                        ast.With,
                        ast.Lambda,
                        ast.Global,
                        ast.While,
                    ),
                ):
                    raise ValueError("UNSAFE_OPERATION")
                if isinstance(node, ast.Call) and ast.dump(node) not in guards(x):
                    if not isinstance(node.func, ast.Name) or node.func.id not in (
                        "str",
                        "ValueError",
                    ):
                        raise ValueError("UNSAFE_CALL")
    return result


def parse_rule(source):
    # Only a finite set of equivalent ASTs. Select an audited operation, never eval text.
    if len(source) > 160 or "#" in source:
        raise ValueError("INVALID_RULE")
    tree = ast.dump(ast.parse(source, mode="eval"))
    for condition, value, other in [
        ("stamp > now", "None", "int(now - stamp)"),
        ("now < stamp", "None", "int(now - stamp)"),
        ("stamp <= now", "int(now - stamp)", "None"),
        ("now >= stamp", "int(now - stamp)", "None"),
    ]:
        if tree == ast.dump(
            ast.parse(f"{value} if {condition} else {other}", mode="eval")
        ):
            return condition
    raise ValueError("UNAPPROVED_RULE")


def age(source, now, stamp):
    if any(
        type(v) not in (int, float) or not math.isfinite(v) or v < 0
        for v in (now, stamp)
    ):
        return None
    if source == ORIGINAL:
        return max(0, int(now - stamp))
    condition = parse_rule(source)
    ok = {
        "stamp > now": not stamp > now,
        "now < stamp": not now < stamp,
        "stamp <= now": stamp <= now,
        "now >= stamp": now >= stamp,
    }
    return int(now - stamp) if ok[condition] else None


def probe(source):
    # Each validation uses a new private set of boundaries, held outside both workspaces.
    rng = random.SystemRandom()
    cases = [
        (42, 43),
        (100, 100),
        (120.5, 30),
        (14, 12.1),
        (14, 14.001),
        (10, None),
        (1, True),
    ]
    for _ in range(24):
        now = rng.uniform(1e6, 2e9)
        cases.append((now, now + rng.uniform(-180, 180)))
    checks = []
    for now, stamp in cases:
        expected = (
            None
            if type(stamp) not in (int, float) or stamp > now
            else math.floor(now - stamp)
        )
        actual = age(source, now, stamp)
        checks.append(
            dict(
                now=now,
                stamp=stamp,
                expected=expected,
                actual=actual,
                passed=expected == actual,
            )
        )
    return dict(
        passed=all(t["passed"] for t in checks),
        checks=checks,
        artifact_digest=sha(source),
        verifier=sha(Path(__file__).read_bytes()),
    )


def version():
    return sha(
        encode(
            {
                str(p.relative_to(BASE).as_posix()): sha(p.read_bytes())
                for glob in [
                    "afq/*.py",
                    "migrations/*.sql",
                    "crates/core/*.rs",
                    "automation/*.py",
                    "automation/subscription_limits.json",
                    "requirements.txt",
                    "Cargo.lock",
                    "web/dist/index.html",
                ]
                for p in sorted(BASE.glob(glob))
            }
        )
    )


def current_rule(db):
    from afq.jobs import sql

    row = sql(
        db,
        """SELECT r.artifact,r.digest,r.status,r.proof,e.body FROM automation_state s
              JOIN automation_releases r ON s.active_release=r.id
              JOIN automation_evidence e ON e.id=r.proof WHERE s.id=1""",
    ).fetchone()
    if row is None:
        return ORIGINAL
    import json

    if (
        row["status"] != "RELEASED"
        or sha(row["artifact"]) != row["digest"]
        or json.loads(row["body"])["artifact_digest"] != row["digest"]
    ):
        raise ValueError("INVALID_RELEASE")
    parse_rule(row["artifact"])
    return row["artifact"]
