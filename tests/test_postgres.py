import re
from typing import TYPE_CHECKING, Protocol

import psycopg
import pytest
from inline_snapshot import snapshot
from psycopg import sql

from telegram_reposter.deliveries import Deliveries, Status, StoreError
from telegram_reposter.postgres import PostgresDeliveries

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg.rows import TupleRow


def test_a_schema_is_held_by_one_run_and_another_schema_is_free(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    with PostgresDeliveries.open(postgres_server, schema=postgres_schema) as held_store:
        with (
            pytest.raises(StoreError) as raised,
            PostgresDeliveries.open(postgres_server, schema=postgres_schema),
        ):
            pass

        held_store.move_cursor(
            chat_id=-1001234567890,
            target=-1009876543210,
            message_id=7,
        )

        with PostgresDeliveries.open(postgres_server, schema=f"{postgres_schema}_other") as other:
            cursor = other.cursor(
                chat_id=-1001234567890,
                target=-1009876543210,
            )

    held = (
        f"another telegram-reposter uses the PostgreSQL schema {postgres_schema!r}; stop it first,"
        " and give each account on one server its own `session` name"
    )

    assert (str(raised.value), cursor) == (held, None)


def test_a_recorded_delivery_is_on_the_server_before_the_store_closes(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    with PostgresDeliveries.open(postgres_server, schema=postgres_schema) as deliveries:
        deliveries.record(
            chat_id=-1001234567890,
            message_ids=[7],
            target=-1009876543210,
            status=Status.SENT,
        )

        with psycopg.connect(postgres_server) as other:
            rows = other.execute(
                sql.SQL("SELECT status FROM {}").format(sql.Identifier(postgres_schema, "deliveries"))
            ).fetchall()

    assert rows == [("sent",)]


class _StoreCall(Protocol):
    def __call__(self, deliveries: Deliveries) -> None: ...


def _read_a_cursor(deliveries: Deliveries) -> None:
    deliveries.cursor(
        chat_id=-1001234567890,
        target=-1009876543210,
    )


def _record_a_delivery(deliveries: Deliveries) -> None:
    deliveries.record(
        chat_id=-1001234567890,
        message_ids=[7],
        target=-1009876543210,
        status=Status.SENT,
    )


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(_read_a_cursor, id="read"),
        pytest.param(_record_a_delivery, id="write"),
    ],
)
def test_a_dropped_connection_is_a_store_error_of_one_line(
    postgres_server: str,
    postgres_schema: str,
    *,
    call: _StoreCall,
) -> None:
    with PostgresDeliveries.open(postgres_server, schema=postgres_schema) as deliveries:
        with psycopg.connect(postgres_server, autocommit=True) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid() AND backend_type = 'client backend'"
            )

        with pytest.raises(StoreError) as raised:
            call(deliveries)

    assert re.fullmatch(r"PostgreSQL: [^\n]+", str(raised.value))


@pytest.mark.parametrize(
    "conninfo",
    [
        pytest.param("db.example.com/reposter", id="no-scheme"),
        pytest.param("postgresql+psycopg://reposter:hunter2@127.0.0.1:1/reposter", id="sqlalchemy-url"),
        pytest.param("postgresql://reposter:hun%ter2@127.0.0.1:1/reposter", id="percent-in-password"),
    ],
)
def test_a_value_that_is_no_connection_string_is_one_line_without_the_password(conninfo: str) -> None:
    with (
        pytest.raises(StoreError) as raised,
        PostgresDeliveries.open(conninfo, schema="account"),
    ):
        pass

    assert str(raised.value) == (
        "PostgreSQL: the postgres value is no connection string, such as postgresql://user@host/database"
    )


def test_a_read_only_server_is_one_line(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    read_only: str = f"{postgres_server}?options=-c%20default_transaction_read_only%3Don"

    with (
        pytest.raises(StoreError) as raised,
        PostgresDeliveries.open(read_only, schema=postgres_schema),
    ):
        pass

    assert str(raised.value) == "PostgreSQL: cannot execute CREATE SCHEMA in a read-only transaction"


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param("a" * 27, id="latin"),
        pytest.param("é" * 13 + "a", id="two-byte-letters"),
    ],
)
def test_a_schema_name_the_server_would_cut_is_one_line(
    postgres_server: str,
    postgres_schema: str,
    *,
    tail: str,
) -> None:
    schema: str = f"{postgres_schema}{tail}"

    with (
        pytest.raises(StoreError) as raised,
        PostgresDeliveries.open(postgres_server, schema=schema),
    ):
        pass

    assert str(raised.value) == (
        f"the PostgreSQL schema name {schema!r} is 64 bytes, longer than the 63 the server keeps;"
        " give the account a shorter `session` name"
    )


def test_a_schema_name_as_long_as_the_server_keeps_opens(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    schema: str = f"{postgres_schema}{'a' * 26}"

    with PostgresDeliveries.open(postgres_server, schema=schema) as deliveries:
        cursor = deliveries.cursor(
            chat_id=-1001234567890,
            target=-1009876543210,
        )

    assert (len(schema.encode()), cursor) == (63, None)


def test_a_schema_name_is_counted_in_the_server_encoding(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    with psycopg.connect(postgres_server, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} ENCODING 'LATIN1' LOCALE 'C' TEMPLATE template0").format(
                sql.Identifier(postgres_schema),
            ),
        )

    latin1_server = psycopg.conninfo.make_conninfo(postgres_server, dbname=postgres_schema)
    schema: str = f"{postgres_schema}{'é' * 13}a"

    with PostgresDeliveries.open(latin1_server, schema=schema) as deliveries:
        cursor = deliveries.cursor(
            chat_id=-1001234567890,
            target=-1009876543210,
        )

    assert (len(schema.encode()), len(schema.encode("latin-1")), cursor) == (64, 51, None)


def test_a_recorded_delivery_reads_back_whatever_the_client_encoding(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    conninfo = psycopg.conninfo.make_conninfo(postgres_server, client_encoding="SQL_ASCII")

    with PostgresDeliveries.open(conninfo, schema=postgres_schema) as deliveries:
        deliveries.record(
            chat_id=-1001234567890,
            message_ids=[7],
            target=-1009876543210,
            status=Status.SENT,
        )

        status = deliveries.status(
            chat_id=-1001234567890,
            message_id=7,
            target=-1009876543210,
        )

    assert status is Status.SENT


@pytest.mark.parametrize(
    "held",
    [
        pytest.param(False, id="free"),
        pytest.param(True, id="held-by-its-owner"),
    ],
)
def test_a_schema_another_role_owns_is_one_line(
    postgres_server: str,
    postgres_schema: str,
    *,
    held: bool,
) -> None:
    with psycopg.connect(postgres_server, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(postgres_schema)))
        admin.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                sql.Identifier(postgres_schema),
                sql.Identifier(postgres_schema),
            ),
        )

        if held:
            admin.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s, 0))",
                (postgres_schema,),
            )

        with (
            pytest.raises(StoreError) as raised,
            PostgresDeliveries.open(postgres_server, schema=postgres_schema),
        ):
            pass

    user = psycopg.conninfo.conninfo_to_dict(postgres_server)["user"]
    assert str(raised.value) == (
        f"the PostgreSQL schema {postgres_schema!r} belongs to {postgres_schema!r}, not to {user!r};"
        f" give the account another `session` name, or make {user!r} the owner of it and its tables"
    )


@pytest.mark.parametrize(
    "rights",
    [
        pytest.param("", id="no-rights"),
        pytest.param("SELECT", id="read-only"),
        pytest.param("SELECT, INSERT, UPDATE, DELETE", id="every-right"),
    ],
)
@pytest.mark.parametrize(
    "table",
    [
        pytest.param("deliveries", id="deliveries"),
        pytest.param("cursors", id="cursors"),
    ],
)
def test_a_table_another_role_owns_is_one_line(
    postgres_server: str,
    postgres_schema: str,
    *,
    rights: str,
    table: str,
) -> None:
    with psycopg.connect(postgres_server, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(postgres_schema),
                sql.Literal(postgres_schema),
            ),
        )

        admin.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                sql.Identifier(postgres_schema),
                sql.Identifier(postgres_schema),
            ),
        )

        admin.execute(
            sql.SQL("CREATE TABLE {}.{} (chat_id bigint)").format(
                sql.Identifier(postgres_schema),
                sql.Identifier(table),
            ),
        )

        if rights:
            admin.execute(
                sql.SQL("GRANT {} ON {}.{} TO {}").format(
                    sql.SQL(rights),
                    sql.Identifier(postgres_schema),
                    sql.Identifier(table),
                    sql.Identifier(postgres_schema),
                ),
            )

        [(database,)] = admin.execute("SELECT current_database()").fetchall()
        admin.execute(
            sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(database),
                sql.Identifier(postgres_schema),
            ),
        )

    conninfo = psycopg.conninfo.make_conninfo(
        postgres_server,
        user=postgres_schema,
        password=postgres_schema,
    )

    with (
        pytest.raises(StoreError) as raised,
        PostgresDeliveries.open(conninfo, schema=postgres_schema),
    ):
        pass

    admin_user = psycopg.conninfo.conninfo_to_dict(postgres_server)["user"]
    assert str(raised.value) == (
        f"the PostgreSQL table {table!r} in the schema {postgres_schema!r} belongs to {admin_user!r}, not to"
        f" {postgres_schema!r}; make {postgres_schema!r} the owner of it"
    )


def test_both_ends_are_set_to_give_up_on_a_lost_machine_within_a_minute(
    monkeypatch: pytest.MonkeyPatch,
    postgres_server: str,
    postgres_schema: str,
) -> None:
    connections: list[psycopg.Connection[TupleRow]] = []
    connect = psycopg.connect

    def keep_connection(
        conninfo: str,
        *,
        autocommit: bool,
        **parameters: str | int,
    ) -> psycopg.Connection[TupleRow]:
        connection = connect(
            psycopg.conninfo.make_conninfo(conninfo, **parameters),
            autocommit=autocommit,
        )

        connections.append(connection)

        return connection

    monkeypatch.setattr(psycopg, "connect", keep_connection)

    with PostgresDeliveries.open(postgres_server, schema=postgres_schema):
        [connection] = connections
        settings = connection.execute(
            "SELECT current_setting('tcp_keepalives_idle'), current_setting('tcp_keepalives_interval'),"
            " current_setting('tcp_keepalives_count'), current_setting('tcp_user_timeout'),"
            " current_setting('lock_timeout'), current_setting('statement_timeout')"
        ).fetchone()

        parameters = connection.info.get_parameters()

    client = {
        name: parameters[name]
        for name in (
            "connect_timeout",
            "keepalives_idle",
            "keepalives_interval",
            "keepalives_count",
            "tcp_user_timeout",
        )
    }

    assert (settings, client) == snapshot(
        (
            ("30", "10", "3", "60000", "1min", "1min"),
            {
                "connect_timeout": "60",
                "keepalives_idle": "30",
                "keepalives_interval": "10",
                "keepalives_count": "3",
                "tcp_user_timeout": "60000",
            },
        )
    )


def test_a_user_who_may_not_create_the_schema_gets_one_line(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    # A new role may connect but not create a schema: https://www.postgresql.org/docs/current/ddl-priv.html#PRIVILEGES-SUMMARY-TABLE
    with psycopg.connect(postgres_server, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(postgres_schema),
                sql.Literal(postgres_schema),
            ),
        )

    conninfo = psycopg.conninfo.make_conninfo(
        postgres_server,
        user=postgres_schema,
        password=postgres_schema,
    )

    with (
        pytest.raises(StoreError) as raised,
        PostgresDeliveries.open(conninfo, schema=postgres_schema),
    ):
        pass

    database = psycopg.conninfo.conninfo_to_dict(postgres_server)["dbname"]
    assert str(raised.value) == f"PostgreSQL: permission denied for database {database}"


def test_a_schema_its_user_already_owns_opens_without_the_right_to_create_one(
    postgres_server: str,
    postgres_schema: str,
) -> None:
    with psycopg.connect(postgres_server, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(postgres_schema),
                sql.Literal(postgres_schema),
            ),
        )

        admin.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                sql.Identifier(postgres_schema),
                sql.Identifier(postgres_schema),
            ),
        )

    conninfo = psycopg.conninfo.make_conninfo(
        postgres_server,
        user=postgres_schema,
        password=postgres_schema,
    )

    with PostgresDeliveries.open(conninfo, schema=postgres_schema) as deliveries:
        cursor = deliveries.cursor(
            chat_id=-1001234567890,
            target=-1009876543210,
        )

    assert cursor is None


def test_a_schema_another_role_makes_after_the_first_check_is_one_line(
    monkeypatch: pytest.MonkeyPatch,
    postgres_server: str,
    postgres_schema: str,
) -> None:
    connect = psycopg.connect

    def racing_connection(
        conninfo: str,
        *,
        autocommit: bool,
        **parameters: str | int,
    ) -> psycopg.Connection[TupleRow]:
        connection = connect(
            psycopg.conninfo.make_conninfo(conninfo, **parameters),
            autocommit=autocommit,
        )

        execute = connection.execute

        def schema_made_before_the_lock(
            query: str,
            parameters: Sequence[int | str] = (),
            /,
        ) -> psycopg.Cursor[TupleRow]:
            if "pg_try_advisory_lock" in query:
                admin = connect(postgres_server, autocommit=True)
                _make_a_schema_of_another_role(admin, schema=postgres_schema)

            return execute(query, parameters)

        monkeypatch.setattr(connection, "execute", schema_made_before_the_lock)

        return connection

    monkeypatch.setattr(psycopg, "connect", racing_connection)

    with (
        pytest.raises(StoreError) as raised,
        PostgresDeliveries.open(postgres_server, schema=postgres_schema),
    ):
        pass

    user = psycopg.conninfo.conninfo_to_dict(postgres_server)["user"]
    assert str(raised.value) == (
        f"the PostgreSQL schema {postgres_schema!r} belongs to {postgres_schema!r}, not to {user!r};"
        f" give the account another `session` name, or make {user!r} the owner of it and its tables"
    )


def _make_a_schema_of_another_role(
    admin: psycopg.Connection[TupleRow],
    *,
    schema: str,
) -> None:
    with admin:
        admin.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(schema)))
        admin.execute(
            sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                sql.Identifier(schema),
                sql.Identifier(schema),
            ),
        )
