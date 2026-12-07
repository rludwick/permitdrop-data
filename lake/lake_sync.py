"""Rebuild feed-store files (today's data/feeds layout) from lake files, one row per record.

  python lake/lake_sync.py --cache <dir of lake files> --out <feed dir> [--asof YYYY-MM-DD] [--only ds/market,...]

Latest non-deleted version of each record; with --asof W: the latest live version seen on or before W, else the
backfill version (imported history). Rows are written back exactly as pulled (the `raw` column). Meta files
(state.json, GeoJSON, PDFs) are copied back under their original names. Needs duckdb. Prints counts only."""
import argparse, glob, gzip, json, os, re, shutil, sys
import duckdb

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--cache', required=True); ap.add_argument('--out', required=True)
    ap.add_argument('--asof', default=None); ap.add_argument('--only', default=''); ap.add_argument('--catalog', default=None)
    ap.add_argument('--manifest', default=None, help='sync only the files this manifest lists (post-QA)')
    a = ap.parse_args(); only = set(x for x in a.only.split(',') if x)
    con = duckdb.connect(); total = 0
    keep = None
    if a.manifest:
        keep = {os.path.normpath(os.path.join(a.cache, f['path'])) for f in json.load(open(a.manifest))['files']}
    for mk_dir in sorted(glob.glob(os.path.join(a.cache, '*', '*'))):
        ds, mk = mk_dir.split(os.sep)[-2:]
        if only and f'{ds}/{mk}' not in only and ds not in only: continue
        files = sorted(p for p in glob.glob(os.path.join(mk_dir, '*.parquet')) if keep is None or os.path.normpath(p) in keep)
        # meta files: original relative name is the part before the content hash
        for m in sorted(glob.glob(os.path.join(mk_dir, '*'))):
            if m.endswith('.parquet'): continue
            base = os.path.basename(m); mm = re.match(r'^(.*)\.([0-9a-f]{12})(\.(.*))?$', base)
            if not mm or (keep is not None and os.path.normpath(m) not in keep): continue
            rel = mm.group(1).replace('__', os.sep) + ('.' + mm.group(4) if mm.group(4) else '')
            dst = os.path.join(a.out, rel) if ds == '_root' else os.path.join(a.out, ds, mk, rel)
            os.makedirs(os.path.dirname(dst) or '.', exist_ok=True); shutil.copyfile(m, dst)
        if not files: continue
        w = f"WHERE seen <= DATE '{a.asof}' OR backfill" if a.asof else ''
        order = "backfill ASC, seen DESC" if a.asof else "seen DESC"
        rows = con.execute(f"""SELECT src_dir, src_file, raw FROM (
                 SELECT *, row_number() OVER (PARTITION BY rid ORDER BY {order}, row_hash) AS k
                 FROM read_parquet({files!r}, union_by_name=true) {w}) WHERE k = 1 AND NOT deleted
               ORDER BY src_dir, src_file, rid""").fetchall()
        cur = None; fo = None
        for sd, sf, raw in rows:
            key = (sd or ds, sf)
            if key != cur:
                if fo: fo.close()
                p = os.path.join(a.out, key[0], mk, f'{sf}.ndjson.gz'); os.makedirs(os.path.dirname(p), exist_ok=True)
                fo = gzip.open(p, 'wt'); cur = key
            fo.write(raw + '\n')
        if fo: fo.close()
        total += len(rows)
        print(f'[pd] sync {ds} {mk}: {len(rows)} rows', flush=True)
    print(f'[pd] sync total {total} rows', flush=True)

if __name__ == '__main__':
    main()
