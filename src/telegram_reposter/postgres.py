"""The delivery store on a PostgreSQL server, one schema per session; it needs the `postgres` extra."""

from contextlib import contextmanager
from typing import TYPE_CHECKING, Final, LiteralString, Self, override

import psycopg
from psycopg import sql

from telegram_reposter.deliveries import Deliveries, Status, StoreError

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Mapping, Sequence

    from psycopg.rows import TupleRow

    from telegram_reposter.types import ChatIdType

__all__ = [
    "PostgresDeliveries",
]

type _QueryType = LiteralString | sql.SQL | sql.Composed

# A chat id passes the 4 bytes of `INTEGER`, such as -1001234567890.
#  https://www.postgresql.org/docs/current/datatype-numeric.html#DATATYPE-INT
_TABLES: Final[tuple[LiteralString, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS deliveries (
        chat_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        target_id BIGINT NOT NULL,
        status TEXT NOT NULL,
        PRIMARY KEY (chat_id, message_id, target_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cursors (
        chat_id BIGINT NOT NULL,
        target_id BIGINT NOT NULL,
        message_id BIGINT NOT NULL,
        PRIMARY KEY (chat_id, target_id)
    )
    """,
)

# The lock outlives a machine that dropped off the network until the server gives up on its connection, after two
#  hours of the system's keepalive by default; these settings free the schema within about a minute. Linux sends no
#  keepalive while a reply waits unacknowledged, so `tcp_user_timeout` bounds that case; a server without it only logs.
#  https://www.postgresql.org/docs/current/runtime-config-connection.html#GUC-TCP-KEEPALIVES-IDLE
#  https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/net/ipv4/tcp_timer.c#L793-L795
#  https://github.com/postgres/postgres/blob/0ae451ff4309f4f5149915d83ce0c43f0d70e293/src/backend/libpq/pqcomm.c#L1935-L1941
_KEEPALIVE: Final[LiteralString] = (
    "SET tcp_keepalives_idle = 30; SET tcp_keepalives_interval = 10; SET tcp_keepalives_count = 3;"
    " SET tcp_user_timeout = 60000"
)


@contextmanager
def _server() -> Generator[None]:
    # `psycopg` does not reconnect, so a lost server ends the run, and the next start reads again what had no row yet.
    try:
        yield
    # A lost server, a user without the right to create the schema or a read-only standby; `libpq` adds a hint on a
    #  second line, and the exit prints one line.
    except psycopg.Error as er:
        msg = f"PostgreSQL: {' '.join(str(er).split())}"
        raise StoreError(msg) from er


class PostgresDeliveries(Deliveries):
    """The store in the schema of one session on a PostgreSQL server."""

    def __init__(self, connection: psycopg.Connection[TupleRow]) -> None:
        self._connection = connection

    @classmethod
    @contextmanager
    def open(
        cls,
        conninfo: str,
        *,
        schema: str,
    ) -> Generator[Self]:
        """The store in `schema` on the server `conninfo` names, created on first use; one run holds it at a time."""
        # The driver's message repeats the value, password included.
        try:
            psycopg.conninfo.conninfo_to_dict(conninfo)
        except psycopg.ProgrammingError:
            msg: str = "PostgreSQL: the postgres value is no connection string, such as postgresql://user@host/database"

            raise StoreError(msg) from None

        # The same limits on this side: a server whose machine dropped off the network fails the next call within
        #  about a minute instead of blocking it with no error.
        #  https://www.postgresql.org/docs/current/libpq-connect.html#LIBPQ-TCP-USER-TIMEOUT
        with _server():
            connection = psycopg.connect(
                conninfo,
                autocommit=True,
                # A `SQL_ASCII` connection, which a server made in the `C` locale gives, reads text as `bytes`.
                #  https://www.psycopg.org/psycopg3/docs/basic/adapt.html#strings-adaptation
                client_encoding="utf8",
                # A server that takes the connection and never answers would hold the start with no error.
                connect_timeout=60,
                keepalives_idle=30,
                keepalives_interval=10,
                keepalives_count=3,
                tcp_user_timeout=60_000,
            )

        with connection:
            store = cls(connection)

            store._execute(_KEEPALIVE)

            # The writes block the event loop, so a lock another session holds or a slow query would stall every target.
            store._execute("SET lock_timeout = 60000")
            store._execute("SET statement_timeout = 60000")

            # The server cuts a longer name in its own encoding, so two such names share one schema under two locks.
            #  https://www.postgresql.org/docs/current/sql-syntax-lexical.html#SQL-SYNTAX-IDENTIFIERS
            [(length, limit)] = store._execute(
                "SELECT octet_length(%s::text), current_setting('max_identifier_length')::int",
                parameters=(schema,),
            ).fetchall()

            if length > limit:
                msg = (
                    f"the PostgreSQL schema name {schema!r} is {length} bytes, longer than the {limit} the server"
                    " keeps; give the account a shorter `session` name"
                )

                raise StoreError(msg)

            # Before the lock too, so a start as the wrong user is told so even while the owner's run holds it.
            exists = store._check_owner(schema)

            # The lock belongs to the connection, so a crashed run releases it too.
            #  https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS
            locked = store._execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                parameters=(schema,),
            ).fetchone()

            if locked is None or not locked[0]:
                msg = (
                    f"another telegram-reposter uses the PostgreSQL schema {schema!r}; stop it first,"
                    " and give each account on one server its own `session` name"
                )

                raise StoreError(msg)

            # Creating a schema needs a right on the whole database, which the owner of an existing one may lack.
            if not exists:
                store._execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))

                # Another user may have made it since the check, and `IF NOT EXISTS` keeps theirs.
                store._check_owner(schema)

            store._execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            for statement in _TABLES:
                store._execute(statement)

            store._check_tables(schema)

            yield store

    @override
    def status(
        self,
        *,
        chat_id: ChatIdType,
        message_id: int,
        target: ChatIdType,
    ) -> Status | None:
        row = self._execute(
            "SELECT status FROM deliveries WHERE chat_id = %s AND message_id = %s AND target_id = %s",
            parameters=(chat_id, message_id, target),
        ).fetchone()

        return None if row is None else Status(row[0])

    @override
    def record(
        self,
        *,
        chat_id: ChatIdType,
        message_ids: Sequence[int],
        target: ChatIdType,
        status: Status,
    ) -> None:
        self._execute_many(
            "INSERT INTO deliveries VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (chat_id, message_id, target_id) DO UPDATE SET status = excluded.status",
            rows=[(chat_id, message_id, target, status.value) for message_id in message_ids],
        )

    @override
    def forget(
        self,
        *,
        chat_id: ChatIdType,
        message_ids: Sequence[int],
        target: ChatIdType,
    ) -> None:
        self._execute_many(
            "DELETE FROM deliveries WHERE chat_id = %s AND message_id = %s AND target_id = %s",
            rows=[(chat_id, message_id, target) for message_id in message_ids],
        )

    @override
    def cursor(
        self,
        *,
        chat_id: ChatIdType,
        target: ChatIdType,
    ) -> int | None:
        row = self._execute(
            "SELECT message_id FROM cursors WHERE chat_id = %s AND target_id = %s",
            parameters=(chat_id, target),
        ).fetchone()

        return None if row is None else row[0]

    @override
    def move_cursor(
        self,
        *,
        chat_id: ChatIdType,
        target: ChatIdType,
        message_id: int,
    ) -> None:
        self._execute(
            "INSERT INTO cursors VALUES (%s, %s, %s) ON CONFLICT (chat_id, target_id)"
            " DO UPDATE SET message_id = greatest(cursors.message_id, excluded.message_id)",
            parameters=(chat_id, target, message_id),
        )

    @override
    def keep_cursors(self, targets: Mapping[ChatIdType, Collection[ChatIdType]]) -> None:
        stored = self._execute("SELECT chat_id, target_id FROM cursors").fetchall()
        self._execute_many(
            "DELETE FROM cursors WHERE chat_id = %s AND target_id = %s",
            rows=[(chat_id, target) for chat_id, target in stored if target not in targets.get(chat_id, ())],
        )

    def _check_owner(self, schema: str) -> bool:
        # Whether the schema exists; it stops when another user owns it.
        for owner, user in self._execute(
            "SELECT pg_get_userbyid(nspowner), current_user FROM pg_namespace WHERE nspname = %s",
            parameters=(schema,),
        ):
            if owner != user:
                msg = (
                    f"the PostgreSQL schema {schema!r} belongs to {owner!r}, not to {user!r}; give the account"
                    f" another `session` name, or make {user!r} the owner of it and its tables"
                )

                raise StoreError(msg)

            return True

        return False

    def _check_tables(self, schema: str) -> None:
        # A schema handed over without its tables would start, and their owner could still change the history.
        for table, owner, user in self._execute(
            "SELECT relname, pg_get_userbyid(relowner), current_user FROM pg_class"
            " WHERE relnamespace = (SELECT oid FROM pg_namespace WHERE nspname = %s)"
            " AND relname IN ('deliveries', 'cursors') AND pg_get_userbyid(relowner) <> current_user"
            " ORDER BY relname",
            parameters=(schema,),
        ):
            msg = (
                f"the PostgreSQL table {table!r} in the schema {schema!r} belongs to {owner!r}, not to {user!r};"
                f" make {user!r} the owner of it"
            )

            raise StoreError(msg)

    def _execute(
        self,
        query: _QueryType,
        *,
        parameters: Sequence[int | str] = (),
    ) -> psycopg.Cursor[TupleRow]:
        with _server():
            return self._connection.execute(query, parameters)

    def _execute_many(
        self,
        query: _QueryType,
        *,
        rows: Sequence[Sequence[int | str]],
    ) -> None:
        with _server(), self._connection.cursor() as cursor:
            cursor.executemany(query, rows)
