import asyncio
from sqlalchemy import text
from app.core.database import engine
from app.models.user import UserRole
from app.models.payment import PaymentType, PaymentStatus
from app.models.result import ResultStatus

COLUMN_ENUM_MAP = {
    ("users", "role"): UserRole,
    ("payment_transactions", "payment_type"): PaymentType,
    ("payment_transactions", "status"): PaymentStatus,
    ("results", "status"): ResultStatus,
    ("result_status_audits", "target_status"): ResultStatus,
}


async def sync_postgres_enums() -> None:
    async with engine.connect() as conn:
        # PostgreSQL requires AUTOCOMMIT to execute ALTER TYPE ... ADD VALUE
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")

        col_res = await conn.execute(
            text("""
                SELECT table_name, column_name, udt_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND data_type = 'USER-DEFINED';
            """)
        )
        db_enum_columns = {(row.table_name, row.column_name): row.udt_name for row in col_res}

        synced_types: set[str] = set()

        for (table, column), py_enum in COLUMN_ENUM_MAP.items():
            pg_type_name = db_enum_columns.get((table, column))
            if not pg_type_name:
                print(f"[SKIP] {table}.{column} not found or not a PostgreSQL enum.")
                continue

            if pg_type_name in synced_types:
                continue

            existing_res = await conn.execute(
                text("""
                    SELECT e.enumlabel
                    FROM pg_type t
                    JOIN pg_enum e ON t.oid = e.enumtypid
                    WHERE t.typname = :typname
                    ORDER BY e.enumsortorder;
                """),
                {"typname": pg_type_name},
            )
            existing_labels = {row.enumlabel for row in existing_res}

            for member in py_enum:
                if member.value not in existing_labels:
                    await conn.execute(
                        text(f"ALTER TYPE {pg_type_name} ADD VALUE IF NOT EXISTS '{member.value}';")
                    )
                    print(f"[ADDED] {pg_type_name} <- '{member.value}'")
                else:
                    print(f"[OK]    {pg_type_name} already has '{member.value}'")

            synced_types.add(pg_type_name)

    await engine.dispose()
    print("\nPostgreSQL enum synchronization complete.")


if __name__ == "__main__":
    asyncio.run(sync_postgres_enums())