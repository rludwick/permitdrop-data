"""Compare two feed-store directories row by row (order ignored). Prints counts only.

  python lake/parity.py <expected dir> <actual dir>     exit 1 if any data file differs"""
import collections, glob, gzip, hashlib, json, os, sys

def rows(p):
    c = collections.Counter()
    with gzip.open(p, 'rt') as f:
        for line in f:
            try: c[hashlib.sha1(json.dumps(json.loads(line), sort_keys=True).encode()).hexdigest()] += 1
            except ValueError: c['<bad json>'] += 1
    return c

def main(exp, act):
    files = sorted(set(os.path.relpath(p, exp) for p in glob.glob(os.path.join(exp, '**', '*'), recursive=True) if os.path.isfile(p)))
    same = diff = missing = 0; by = collections.Counter()
    for rel in files:
        a = os.path.join(act, rel)
        if not os.path.exists(a): missing += 1; by[rel.split(os.sep)[0] + ' missing'] += 1; continue
        if rel.endswith('.ndjson.gz'):
            e, g = rows(os.path.join(exp, rel)), rows(a)
            if e == g: same += 1
            else:
                diff += 1; by[rel.split(os.sep)[0] + ' differ'] += 1
                print(f'[pd] differs: {rel.split(os.sep)[0]} {rel.split(os.sep)[1]} expected {sum(e.values())} rows, got {sum(g.values())}, '
                      f'{sum((e - g).values())} missing, {sum((g - e).values())} extra', flush=True)
        else:
            if open(os.path.join(exp, rel), 'rb').read() == open(a, 'rb').read(): same += 1
            else: diff += 1; by[rel.split(os.sep)[0] + ' differ'] += 1
    print(f'[pd] parity: {same} same, {diff} differ, {missing} missing of {len(files)} files; {dict(by)}', flush=True)
    sys.exit(1 if diff or missing else 0)

if __name__ == '__main__':
    main(*sys.argv[1:3])
