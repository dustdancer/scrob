"""Join this fork's sort_title migration and the original's v2.45 migrations.

titlesortkey keeps its place in the chain: databases of this fork already stand on it, and a changed
parent would make them skip the original's newer migrations.

Revision ID: communityv245
Revises: titlesortkey, b7d3e9f1a2c4
"""

revision = "communityv245"
down_revision = ("titlesortkey", "b7d3e9f1a2c4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
