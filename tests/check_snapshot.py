"""CI check for snapshot deletes (audit E): after a full re-pull that lost OBJECTID_1 10 and changed 2,
the synced file holds rows 1-9 with the new value for 2. Prints counts only."""
import gzip, json, sys
rows = [json.loads(l) for l in gzip.open(sys.argv[1], 'rt')]
ids = sorted(r['OBJECTID_1'] for r in rows); two = [r['Year_Built'] for r in rows if r['OBJECTID_1'] == 2]
ok = ids == list(range(1, 10)) and two == [2052]
print(f'[pd] snapshot check: {len(rows)} rows, {"ok" if ok else "FAILED"}'); sys.exit(0 if ok else 1)
