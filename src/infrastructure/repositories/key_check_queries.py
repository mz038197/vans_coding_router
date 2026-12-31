"""Time driver calls only. The repository still owns the transaction and connection."""

from typing import Any

from src.application.key_check_timing import Elapsed


class KeyCheckQueries:
    def __init__(self, connection: Any, query: Elapsed):
        self.connection = connection
        self.query = query

    def execute(self, *args: Any) -> "_Result":
        return _Result(self.query.measure(self.connection.execute, *args), self.query)


class _Result:
    def __init__(self, cursor: Any, query: Elapsed):
        self.cursor = cursor
        self.query = query

    def fetchone(self) -> Any:
        return self.query.measure(self.cursor.fetchone)

    def fetchall(self) -> Any:
        return self.query.measure(self.cursor.fetchall)
