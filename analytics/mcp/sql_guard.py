"""SQL 안전 검사: AI가 만든 SQL을 실행하기 전에 '읽기 전용 + 허용된 테이블만 + 행 수 제한'을 강제한다.

통과 조건
- 문장 1개만(; 로 여러 문장 이어 붙이기 금지)
- SELECT(WITH, UNION 포함)만. INSERT/UPDATE/DELETE/CREATE/DROP/ALTER 등은 거부
- 읽는 테이블은 ALLOWED_TABLES만(WITH로 만든 임시 이름은 허용)
- 가장 바깥 결과에 LIMIT이 없거나 max_rows보다 크면 max_rows로 맞춤
"""
from __future__ import annotations

import sqlglot
from sqlglot import exp

ALLOWED_TABLES = {"events_live"}          # game_analytics.events_live 뷰만 허용
ALLOWED_DATABASE = "game_analytics"

_FORBIDDEN = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter,
              exp.Merge, exp.Command, exp.TruncateTable)


class UnsafeSQL(ValueError):
    """읽기 전용 규칙을 어긴 SQL"""


def check(sql: str, max_rows: int = 200) -> str:
    """검사를 통과하면 LIMIT이 보장된 Trino(Athena) SQL을 돌려주고, 아니면 UnsafeSQL을 던진다."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="trino") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise UnsafeSQL(f"SQL 문법 오류: {e}") from None
    if len(statements) != 1:
        raise UnsafeSQL("SQL은 한 문장만 실행할 수 있어요.")
    stmt = statements[0]
    if not isinstance(stmt, exp.Query):
        raise UnsafeSQL(f"읽기(SELECT)만 허용돼요. 받은 문장 종류: {type(stmt).__name__}")
    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN):
            raise UnsafeSQL(f"허용되지 않는 구문이에요: {type(node).__name__}")

    cte_names = {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE)}
    for table in stmt.find_all(exp.Table):
        name = table.name.lower()
        db = (table.db or "").lower()
        if not db and name in cte_names:
            continue                                   # WITH로 만든 임시 결과
        if name not in ALLOWED_TABLES or db not in ("", ALLOWED_DATABASE):
            raise UnsafeSQL(f"읽을 수 없는 테이블이에요: {table.sql(dialect='trino')} "
                            f"(허용: {ALLOWED_DATABASE}.events_live)")

    limit = stmt.args.get("limit")
    current = None
    if limit is not None and isinstance(limit.expression, exp.Literal) and limit.expression.is_int:
        current = int(limit.expression.this)
    if current is None or current > max_rows:
        stmt = stmt.limit(max_rows)
    return stmt.sql(dialect="trino")
