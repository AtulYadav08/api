from pathlib import Path
import re

sql = Path('upgrade_preview.sql').read_text(errors='ignore')
lines = sql.splitlines()

running_re = re.compile(r"--\s*Running upgrade\s*(.*)", re.IGNORECASE)
drop_re = re.compile(r"\b(DROP\s+(?:TABLE|COLUMN|INDEX|CONSTRAINT|SEQUENCE)\b.*)", re.IGNORECASE)

blocks = []
current_block = None
for i, ln in enumerate(lines):
    m = running_re.search(ln)
    if m:
        current_block = m.group(1).strip()
    dm = drop_re.search(ln)
    if dm:
        blocks.append((i+1, dm.group(1).strip(), current_block))

for idx, drop_sql, block in blocks:
    print(f"Line {idx}: {drop_sql}")
    print(f"  Migration block: {block}")
    print()
