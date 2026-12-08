"""Add unique indexes of the submission and metadata object names in a project, and an index of the
submission publication dates.

Submission names are unique within a project, and metadata object names are unique by object type
within a project. Until now only the application checked this, so two concurrent requests could store
the same name. The indexes also serve the lookups by name, and the lookups of a project's submissions.

The upgrade fails, without changing anything, if a table already has duplicate names. They must be
renamed or removed first, which this migration does not decide.

The sync endpoints, which are called often, list the submissions published within a period, so the
publication date is indexed too.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261203_01"
down_revision = "20261016_01"
branch_labels = None
depends_on = None


# How many duplicate names are reported for each table if the upgrade fails.
_REPORTED_DUPLICATES = 10


def _duplicates(table: str, columns: list[str]) -> list[str]:
    """Describe at most _REPORTED_DUPLICATES duplicates of the columns in the table, for the error message.

    A row with NULL in any of the columns is skipped, since a unique index does not compare NULLs.
    """

    column_list = ", ".join(columns)
    not_null = " AND ".join(f"{column} IS NOT NULL" for column in columns)
    rows = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT {column_list}, COUNT(*) FROM {table} "
                f"WHERE {not_null} "
                f"GROUP BY {column_list} HAVING COUNT(*) > 1 "
                f"ORDER BY {column_list} LIMIT :limit"
            ),
            {"limit": _REPORTED_DUPLICATES},
        )
        .fetchall()
    )
    return [
        ", ".join(f"{column} '{value}'" for column, value in zip(columns, row[:-1], strict=True))
        + f" ({row[-1]} {table})"
        for row in rows
    ]


def upgrade() -> None:
    if not {"submissions", "objects"} <= set(sa.inspect(op.get_bind()).get_table_names()):
        return

    # Both tables are checked before any index is created.
    duplicates = [
        *_duplicates("submissions", ["project_id", "name"]),
        *_duplicates("objects", ["project_id", "object_type", "name"]),
    ]
    if duplicates:
        raise RuntimeError(
            "Submission names must be unique within a project, and metadata object names unique by object "
            "type within a project. Rename or remove the duplicates before upgrading. Duplicate names: "
            + "; ".join(duplicates)
            + "."
        )

    op.create_index(
        "uq_submissions_submission_name", "submissions", ["project_id", "name"], unique=True, if_not_exists=True
    )
    op.create_index(
        "uq_objects_object_name", "objects", ["project_id", "object_type", "name"], unique=True, if_not_exists=True
    )
    op.create_index("ix_submissions_published", "submissions", ["published"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_submissions_published", table_name="submissions", if_exists=True)
    op.drop_index("uq_objects_object_name", table_name="objects", if_exists=True)
    op.drop_index("uq_submissions_submission_name", table_name="submissions", if_exists=True)
