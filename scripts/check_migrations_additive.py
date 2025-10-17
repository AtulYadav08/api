"""
Scan Alembic migration files under migrations/versions and report any drop_* or DROP statements
that appear inside the upgrade() function. This helps detect destructive operations that would
remove tables/columns/indexes during an upgrade.

Usage:
  python scripts/check_migrations_additive.py

This script prints a report listing any migrations that contain drop operations in their upgrade()
block. If the report is empty, the migrations look additive (no drops detected in upgrade()).
"""
import re
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
VERSIONS = ROOT / "migrations" / "versions"

DROP_PATTERNS = [
    re.compile(r"op\.drop_table\("),
    re.compile(r"op\.drop_column\("),
    re.compile(r"op\.drop_index\("),
    re.compile(r"op\.drop_constraint\("),
    re.compile(r"drop_table\("),
    re.compile(r"drop_column\("),
    re.compile(r"DROP TABLE", re.IGNORECASE),
    re.compile(r"DROP COLUMN", re.IGNORECASE),
    re.compile(r"drop_index\("),
    re.compile(r"drop_constraint\("),
]


def check_file(path: pathlib.Path):
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    in_upgrade = False
    upgrade_lines = []
    found = []

    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("def upgrade"):  # begin upgrade block
            in_upgrade = True
            upgrade_lines = []
            continue
        if stripped.startswith("def downgrade") and in_upgrade:
            # end of upgrade block
            in_upgrade = False
            # scan collected upgrade_lines
            for ln_no, ln in upgrade_lines:
                for pat in DROP_PATTERNS:
                    if pat.search(ln):
                        found.append((ln_no, ln.strip()))
            upgrade_lines = []
            continue
        if in_upgrade:
            upgrade_lines.append((i, line))

    # If file ended while still in upgrade block, scan collected lines
    if in_upgrade and upgrade_lines:
        for ln_no, ln in upgrade_lines:
            for pat in DROP_PATTERNS:
                if pat.search(ln):
                    found.append((ln_no, ln.strip()))

    return found


def main():
    if not VERSIONS.exists():
        print("No migrations/versions directory found at:", VERSIONS)
        return

    any_found = False
    for p in sorted(VERSIONS.glob("*.py")):
        found = check_file(p)
        if found:
            any_found = True
            print(f"\n[DESTRUCTIVE OPERATIONS FOUND IN UPGRADE] {p.name}")
            for ln_no, ln in found:
                print(f"  {ln_no}: {ln}")

    if not any_found:
        print("No drop operations detected in upgrade() blocks of migration files. Migrations look additive.")


if __name__ == "__main__":
    main()
