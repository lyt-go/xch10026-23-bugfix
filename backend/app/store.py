"""Durable module records; a write transaction holds its snapshot through validation.

事务支持重入：动作服务内部再 ``with store.edit(...)`` 做联动时复用外层连接，
避免 SQLite 同一库的嵌套写事务互相等待锁（此前会在动作已落库后抛锁超时，
造成服务端已生效、接口却报错、两边状态脱节）。

幂等台账：响应丢失后重投同一操作时，按 request_id 取回同一次结果，
既不会把同一次异常登记写成第二条处置，也不会把在途实做写成未做。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS idempotency_ledger ("
                "request_id TEXT PRIMARY KEY, scope TEXT NOT NULL, result TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        active = self.active.get()
        if active is not None:
            # 重入：复用外层事务与连接。内层模块的修改在退出时立即写回
            # 同一事务（与外层一起原子提交/回滚），避免跨模块改动随临时列表丢失。
            db = active[0]
            nested_records = self.read(db, module)
            token = self.active.set((db, module, nested_records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(nested_records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)
            return

        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    # ---- 幂等台账 ----

    def idem_get(self, request_id: str, scope: str) -> dict[str, Any] | None:
        """取回同一请求的已落库结果；不同 scope（动作/登记）互不串用。"""
        if not request_id:
            return None
        active = self.active.get()
        if active is not None:
            db = active[0]
            row = db.execute(
                "SELECT result FROM idempotency_ledger WHERE request_id=? AND scope=?",
                (request_id, scope),
            ).fetchone()
        else:
            with closing(self.connect()) as db:
                row = db.execute(
                    "SELECT result FROM idempotency_ledger WHERE request_id=? AND scope=?",
                    (request_id, scope),
                ).fetchone()
        return json.loads(row[0]) if row else None

    def idem_put(self, request_id: str, scope: str, result: dict[str, Any]) -> None:
        if not request_id:
            return
        payload = json.dumps(result, ensure_ascii=False)
        active = self.active.get()
        if active is not None:
            active[0].execute(
                "INSERT OR REPLACE INTO idempotency_ledger VALUES (?,?,?)",
                (request_id, scope, payload),
            )
        else:
            with closing(self.connect()) as db, db:
                db.execute(
                    "INSERT OR REPLACE INTO idempotency_ledger VALUES (?,?,?)",
                    (request_id, scope, payload),
                )

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
