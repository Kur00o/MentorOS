"""remove the HOD role

Revision ID: 0003_remove_hod
Revises: 0002_data_import
Create Date: 2026-12-09

The product now supports three roles: student, mentor and admin. Department
leadership is handled by admins, so the HOD-specific department link is no
longer needed.

* users.role: existing `hod` accounts are converted to `mentor`.
* meetings.requested_by: `hod` becomes `admin`.
* departments.hod_user_id: dropped.
* Role and requested_by check constraints are tightened accordingly.

Downgrade restores the old schema (the dropped link stays empty and converted
users are not re-labelled, because those changes cannot be inverted reliably).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_remove_hod"
down_revision: Union[str, None] = "0002_data_import"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Re-label data while the old constraints still permit the target values.
    op.execute("UPDATE users SET role = 'mentor' WHERE role = 'hod'")
    op.execute("UPDATE meetings SET requested_by = 'admin' WHERE requested_by = 'hod'")

    with op.batch_alter_table("departments") as b:
        # Postgres drops the dependent FK with the column; the SQLite batch
        # rebuild omits both.
        b.drop_column("hod_user_id")

    with op.batch_alter_table("users") as b:
        b.drop_constraint("role", type_="check")
        b.create_check_constraint("role", "role in ('student','mentor','admin')")

    with op.batch_alter_table("meetings") as b:
        b.drop_constraint("requested_by", type_="check")
        b.create_check_constraint("requested_by", "requested_by in ('mentor','student','admin','system')")


def downgrade() -> None:
    with op.batch_alter_table("meetings") as b:
        b.drop_constraint("requested_by", type_="check")
        b.create_check_constraint("requested_by", "requested_by in ('mentor','student','hod','system')")

    with op.batch_alter_table("users") as b:
        b.drop_constraint("role", type_="check")
        b.create_check_constraint("role", "role in ('student','mentor','hod','admin')")

    with op.batch_alter_table("departments") as b:
        b.add_column(sa.Column("hod_user_id", sa.Integer(), nullable=True))
        b.create_foreign_key(
            "fk_departments_hod_user_id_users",
            "users",
            ["hod_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
