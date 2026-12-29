"""按会话（api_key_id）隔离的 DuckDB 内存连接注册表。

默认实现是全局共享一个 `:memory:` DuckDB 连接，导致不同会话上传的
表互相可见、同名表还会冲突。这里改为每个 api_key_id 维护一个独立的
内存连接，实现会话级数据隔离。
"""

import threading

import duckdb


class DuckDBRegistry:
    """按 key 维护独立 DuckDB 内存连接。"""

    def __init__(self) -> None:
        self._conns: dict[str, duckdb.DuckDBPyConnection] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> duckdb.DuckDBPyConnection:
        """返回 key 对应的连接，不存在则按需创建。

        每个 key 一个独立的内存库，彼此不可见。
        """
        with self._lock:
            conn = self._conns.get(key)
            if conn is None:
                conn = duckdb.connect(database=":memory:")
                self._conns[key] = conn
            return conn

    def close_all(self) -> None:
        """关闭所有连接（应用关闭时调用）。"""
        with self._lock:
            for conn in self._conns.values():
                conn.close()
            self._conns.clear()
