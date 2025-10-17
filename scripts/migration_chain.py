"""
Scan migrations/versions and print an ordered path from a start revision to a target/head revision.
Usage:
  python migration_chain.py --from <rev> --to <rev>
If --to is omitted, prints path from --from to all reachable heads.
"""
import os
import re
import argparse

MIGRATIONS_DIR = os.path.join(os.path.dirname(__file__), '..', 'migrations', 'versions')

rev_re = re.compile(r"^revision\s*=\s*['\"](?P<rev>[0-9a-f]+)['\"]", re.IGNORECASE | re.MULTILINE)
down_rev_re = re.compile(r"^down_revision\s*=\s*['\"](?P<down>[0-9a-f, ]*)['\"]", re.IGNORECASE | re.MULTILINE)

def parse_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        txt = f.read()
    rev_m = rev_re.search(txt)
    down_m = down_rev_re.search(txt)
    rev = rev_m.group('rev') if rev_m else None
    down = down_m.group('down') if down_m else None
    if down:
        down = [d.strip() for d in down.split(',') if d.strip()]
    else:
        down = []
    return rev, down


def build_graph():
    files = [os.path.join(MIGRATIONS_DIR, f) for f in os.listdir(MIGRATIONS_DIR) if f.endswith('.py')]
    rev_to_file = {}
    parents = {}
    children = {}
    for p in files:
        rev, down = parse_file(p)
        if not rev:
            continue
        rev_to_file[rev] = p
        parents[rev] = down
        for d in down:
            children.setdefault(d, []).append(rev)
    return rev_to_file, parents, children


def find_path(start, target, rev_to_file, parents, children):
    # BFS from start forward following children until target
    from collections import deque
    q = deque([[start]])
    seen = set([start])
    while q:
        path = q.popleft()
        node = path[-1]
        if node == target:
            return path
        for c in children.get(node, []):
            if c in seen:
                continue
            seen.add(c)
            q.append(path + [c])
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--from', dest='start', required=True)
    parser.add_argument('--to', dest='target', required=False)
    args = parser.parse_args()
    rev_to_file, parents, children = build_graph()
    start = args.start
    target = args.target
    if start not in rev_to_file:
        print(f"Start revision {start} not found in migrations folder")
        return
    if target:
        if target not in rev_to_file:
            print(f"Target revision {target} not found in migrations folder")
            return
        path = find_path(start, target, rev_to_file, parents, children)
        if not path:
            print(f"No path found from {start} to {target}")
            return
        for rev in path[1:]:
            print(rev, os.path.basename(rev_to_file[rev]))
    else:
        # print all reachable revisions from start using BFS
        from collections import deque
        q = deque([start])
        seen = set([start])
        order = []
        while q:
            node = q.popleft()
            for c in children.get(node, []):
                if c in seen:
                    continue
                seen.add(c)
                order.append(c)
                q.append(c)
        for rev in order:
            print(rev, os.path.basename(rev_to_file[rev]))

if __name__ == '__main__':
    main()
