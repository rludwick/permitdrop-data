"""Quality checks on a build's output before anything is uploaded. Prints counts only.

  python lake/qa.py <out dir> [--catalog <catalog dir>]

Each written file gets a verdict; failing files are removed from out/manifest.json (held) and listed in out/qa.json.
Exit code 0 even when files are held, so the healthy partitions still publish; exit 2 on a person-column or secret hit."""
import json, os, re, sys, argparse
sys.path.insert(0, os.path.dirname(__file__))
import canon, duckdb

SECRET = r'(ghp_|github_pat_|sk_live_|sk_test_|AKIA[0-9A-Z]{16}|xox[bpa]-|-----BEGIN)'

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('out'); ap.add_argument('--catalog', default=None)
    a = ap.parse_args()
    man = json.load(open(os.path.join(a.out, 'manifest.json')))
    con = duckdb.connect(); report = {'files': [], 'held': [], 'fatal': []}
    keep = []
    for e in man['files']:
        if not e['path'].endswith('.parquet'): keep.append(e); continue
        p = os.path.join(a.out, e['path']); q = f"read_parquet('{p}')"
        cols = e.get('columns', []); event = 'date' in cols and 'type_raw' in cols
        r = {'path': e['path'], 'rows': e['rows'], 'problems': []}
        bad_cols = canon.person_cols(cols)
        if bad_cols: r['problems'].append(f'person columns {bad_cols}'); report['fatal'].append(e['path'])
        if con.execute(f"SELECT count(*) FROM {q} WHERE regexp_matches(raw, '{SECRET}')").fetchone()[0]:
            r['problems'].append('secret pattern in raw'); report['fatal'].append(e['path'])
        if e['rows'] == 0: r['problems'].append('no rows')
        dup = con.execute(f"SELECT count(*) - count(DISTINCT (rid, row_hash)) FROM {q}").fetchone()[0]
        if dup: r['problems'].append(f'{dup} duplicate versions')
        nulls = con.execute(f"SELECT count(*) FILTER (WHERE rid IS NULL) FROM {q}").fetchone()[0]
        if nulls: r['problems'].append(f'{nulls} rows without rid')
        if event:
            s = con.execute(f"""SELECT count(*) FILTER (WHERE date IS NULL), count(*) FILTER (WHERE date > seen + 1),
                count(*) FILTER (WHERE date < DATE '1900-01-01'), count(*) FILTER (WHERE lat = 0 OR lon = 0),
                count(*) FILTER (WHERE lat IS NOT NULL AND (abs(lat) > 90 OR (lat < -60 AND lon > 0))),
                count(*) FILTER (WHERE naddr IS NULL), count(*) FROM {q}""").fetchone()
            r.update(nullDate=s[0], future=s[1], before1900=s[2], zeroPoint=s[3], swapped=s[4], noAddr=s[5])
            if s[0] and e.get('partition') != 'nodate': r['problems'].append(f'{s[0]} rows without date outside the nodate partition')
            # future-dated rows are kept but flagged; as-of readers drop them (PLAN 7)
        # row count vs the partition this file replaces (catalog), a drop over 30% holds it
        if a.catalog:
            cat = os.path.join(a.catalog, 'files', e['dataset'], f"{e['market']}.json")
            if os.path.exists(cat):
                prev = [x for x in json.load(open(cat))['files'] if x.get('partition') == e['partition']]
                pr = sum(x['rows'] for x in prev)
                if pr and e['rows'] < pr * 0.7: r['problems'].append(f'rows fell from {pr} to {e["rows"]}')
                if pr and e['rows'] < pr: r['problems'].append('fewer rows than before (versions are never removed)')
        # held (not published): person columns, secrets, missing rids, an empty file, dated rows in the wrong place,
        # or fewer rows than the partition it replaces. Duplicate versions are reported only.
        held = any('duplicate' not in x for x in r['problems'])
        (report['held'] if held else keep).append(e if not held else e['path'])
        report['files'].append(r)
    man['files'] = keep
    json.dump(man, open(os.path.join(a.out, 'manifest.json'), 'w'), indent=1, default=str)
    json.dump(report, open(os.path.join(a.out, 'qa.json'), 'w'), indent=1, default=str)
    print(f"[pd] qa: {len(report['files'])} files checked, {len(report['held'])} held, {len(report['fatal'])} fatal")
    sys.exit(2 if report['fatal'] else 0)

if __name__ == '__main__':
    main()
