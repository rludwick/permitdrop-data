"""Build or update the Parquet lake for some dataset/market partitions.

  python lake/build.py --in <dir in feed-store layout> --cache <dir of current lake files> --out <dir> [--seen YYYY-MM-DD]

Input: <dataset>/<market>/*.ndjson.gz (+ geojson copied as is). For each dataset/market it canonicalizes rows
(lake/canon.py), merges them as new versions with what the lake already holds (only rows whose content changed are
added), and writes one Parquet file per event month (event datasets) or one file per table (reference datasets),
sorted by prop_key and date. Writes out/manifest.json: one entry per written file. Needs duckdb."""
import argparse, datetime, glob, gzip, hashlib, json, os, shutil, sys, tempfile
sys.path.insert(0, os.path.dirname(__file__))
import canon


EVENT_COLS = {'rid': 'VARCHAR', 'dataset': 'VARCHAR', 'market': 'VARCHAR', 'date': 'DATE', 'applied': 'DATE', 'avail': 'DATE',
              'avail_est': 'DATE', 'closed': 'DATE', 'closed_seen': 'DATE', 'status': 'VARCHAR', 'type_raw': 'VARCHAR',
              'sub_raw': 'VARCHAR', 'description': 'VARCHAR', 'amount': 'DOUBLE', 'address': 'VARCHAR', 'naddr': 'VARCHAR',
              'unit': 'VARCHAR', 'city_raw': 'VARCHAR', 'zip': 'VARCHAR', 'lat': 'DOUBLE', 'lon': 'DOUBLE', 'parcel_id': 'VARCHAR',
              'link': 'VARCHAR', 'contractor_key': 'VARCHAR', 'contractor_named': 'BOOLEAN', 'raw': 'VARCHAR', 'seen': 'DATE',
              'deleted': 'BOOLEAN', 'row_hash': 'VARCHAR', 'backfill': 'BOOLEAN', 'asof_pull': 'BOOLEAN', 'asof': 'DATE', 'src_file': 'VARCHAR', 'src_dir': 'VARCHAR'}
MAX_FILE = 64 * 1024 * 1024

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()

def empty(p):
    """A row file with no rows: kept as a meta file, so sync gives it back."""
    if not p.endswith('.ndjson.gz'): return False
    with gzip.open(p, 'rt') as f:
        return not any(l.strip() for l in f)

def write_canon(files, dataset, market, seen, dst, backfill, store_dir):
    n = bad = 0
    nogroup = {}  # rows with no source id, by date+address+type group
    with gzip.open(dst, 'wt') as fo:
        for f in files:
            with gzip.open(f, 'rt') as fi:
                for line in fi:
                    try: r = json.loads(line)
                    except ValueError: bad += 1; continue
                    if isinstance(r, dict) and dataset == 'permits' and market == 'oklahoma-city-ok': r['_pt'] = r.get('pt')
                    c = canon.canon(dataset, market, r, seen, backfill)
                    if c is None: bad += 1; continue
                    c['src_file'] = os.path.basename(f).split('.')[0]; c['src_dir'] = store_dir  # feed-store file it came from (lake_sync rebuilds it)
                    if c.get('rid') is None: nogroup.setdefault(c.pop('_group'), []).append(c); continue
                    fo.write(json.dumps(c, default=str) + '\n'); n += 1
        # rid = group + content hash, so a row joining the group later changes no existing rid (audit D);
        # a counter only for exact duplicates
        for g, rows in nogroup.items():
            dup = {}
            for c in sorted(rows, key=lambda x: x['row_hash']):
                h = c['row_hash'][:16]; k = dup[h] = dup.get(h, -1) + 1
                c['rid'] = f'{dataset}:{market}:h{g}-{h}' + (f'-{k}' if k else ''); fo.write(json.dumps(c, default=str) + '\n'); n += 1
    return n, bad

def stats(con, path, event):
    q = f"read_parquet('{path}')"
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {q}").fetchall()]
    row = con.execute(f"SELECT count(*), count(DISTINCT rid) FROM {q}").fetchone()
    e = {'rows': row[0], 'rids': row[1], 'columns': cols}
    if event:
        d = con.execute(f"SELECT min(date), max(date), min(lat), max(lat), min(lon), max(lon), max(seen) FROM {q}").fetchone()
        e.update(minDate=str(d[0]) if d[0] else None, maxDate=str(d[1]) if d[1] else None,
                 bbox=[d[4], d[2], d[5], d[3]] if d[2] is not None else None, maxSeen=str(d[6]))
        e['zips'] = [r[0] for r in con.execute(f"SELECT DISTINCT zip FROM {q} WHERE zip IS NOT NULL ORDER BY 1 LIMIT 400").fetchall()]
    return e

def build_one(con, dataset, market, files, cache, out, seen, tmp, backfill=False, store_dir=None, snapshot=False):
    event = dataset in canon.EVENT
    src = os.path.join(tmp, f'{dataset}--{market}.ndjson.gz')
    n, bad = write_canon(files, dataset, market, seen, src, backfill, store_dir or dataset)
    if n == 0: return [], {'rows_in': 0, 'skipped': bad}
    if event:
        cols = '{' + ', '.join(f"'{k}': '{v}'" for k, v in EVENT_COLS.items()) + '}'
        con.execute(f"CREATE OR REPLACE TABLE new AS SELECT * FROM read_json('{src}', format='newline_delimited', columns={cols})")
    else:
        con.execute(f"""CREATE OR REPLACE TABLE new AS SELECT * REPLACE (CAST(seen AS DATE) AS seen, CAST("asof" AS DATE) AS "asof")
                        FROM read_json('{src}', format='newline_delimited', sample_size=-1, union_by_name=true)""")
    # one source pull can hold separate records under one id (renewals, two tables): those rows get id@date
    # (events, when their dates differ) or id~<hash12>, so none is lost as an older 'version'
    split = con.execute("SELECT coalesce(sum(c), 0) FROM (SELECT count(*) AS c FROM new GROUP BY rid HAVING count(DISTINCT row_hash) > 1)").fetchone()[0]
    if event:
        con.execute("""UPDATE new SET rid = CASE WHEN c.nd = c.n THEN new.rid || '@' || CAST(new.date AS VARCHAR)
                                                ELSE new.rid || '~' || left(new.row_hash, 12) END
                       FROM (SELECT rid AS crid, count(DISTINCT row_hash) AS n, count(DISTINCT date) AS nd FROM new
                             GROUP BY rid HAVING count(DISTINCT row_hash) > 1) c WHERE new.rid = c.crid""")
    else:
        con.execute("""UPDATE new SET rid = new.rid || '~' || left(new.row_hash, 12)
                       FROM (SELECT rid AS crid FROM new GROUP BY rid HAVING count(DISTINCT row_hash) > 1) c WHERE new.rid = c.crid""")
    old = sorted(glob.glob(os.path.join(cache, dataset, market, '*.parquet')))
    if old:
        con.execute(f"CREATE OR REPLACE TABLE old AS SELECT * FROM read_parquet({old!r}, union_by_name=true)")
    else:
        con.execute("CREATE OR REPLACE TABLE old AS SELECT * FROM new WHERE false")
    # one version per (rid, row_hash) in this batch; keep only versions that differ from the latest one we hold
    con.execute("""CREATE OR REPLACE TABLE latest AS SELECT rid, row_hash FROM old
                   QUALIFY row_number() OVER (PARTITION BY rid ORDER BY seen DESC, row_hash) = 1""")
    con.execute("""CREATE OR REPLACE TABLE addv AS SELECT * EXCLUDE (k, l_rid, l_hash) FROM (
                     SELECT n.*, l.rid AS l_rid, l.row_hash AS l_hash FROM (
                       SELECT *, row_number() OVER (PARTITION BY rid, row_hash ORDER BY seen) AS k FROM new) n
                     LEFT JOIN latest l ON l.rid = n.rid)
                   WHERE k = 1 AND (l_rid IS NULL OR l_hash <> row_hash)""")
    removed = 0
    if snapshot and old:
        # full re-pull (audit E): a record live in the lake but absent from this pull gets a `deleted` version.
        # Guard: a pull holding under 90% of the live records is treated as incomplete and deletes nothing.
        live = con.execute("""SELECT count(*) FROM (SELECT * FROM old
                     QUALIFY row_number() OVER (PARTITION BY rid ORDER BY seen DESC, row_hash) = 1) WHERE NOT deleted""").fetchone()[0]
        have = con.execute("SELECT count(DISTINCT rid) FROM new").fetchone()[0]
        if live and have < 0.9 * live:
            print(f'[pd] WARN {dataset} {market}: snapshot holds {have} of {live} live records, no deletes', flush=True)
        else:
            con.execute(f"""CREATE OR REPLACE TABLE gone AS SELECT * REPLACE (true AS deleted, DATE '{seen}' AS seen,
                               'deleted:' || row_hash AS row_hash) FROM (SELECT * FROM old
                             QUALIFY row_number() OVER (PARTITION BY rid ORDER BY seen DESC, row_hash) = 1)
                           WHERE NOT deleted AND rid NOT IN (SELECT rid FROM new)""")
            removed = con.execute("SELECT count(*) FROM gone").fetchone()[0]
            if removed: con.execute("CREATE OR REPLACE TABLE addv AS SELECT * FROM addv UNION ALL BY NAME SELECT * FROM gone")
    added = con.execute("SELECT count(*) FROM addv").fetchone()[0]
    if added == 0: return [], {'rows_in': n, 'skipped': bad, 'new_versions': 0}
    con.execute("CREATE OR REPLACE TABLE allv AS SELECT * FROM old UNION ALL BY NAME SELECT * FROM addv")
    key = "coalesce(naddr, '')" if event else 'rid'
    if event:
        # addr_key: build-time address key (market|zip|naddr|unit). prop_key is set later by the propindex step.
        con.execute("""CREATE OR REPLACE TABLE allv AS SELECT * EXCLUDE (first_seen, addr_key), min(seen) OVER (PARTITION BY rid) AS first_seen,
                         CASE WHEN naddr IS NOT NULL THEN market || '|' || coalesce(zip, '') || '|' || naddr || '|' || coalesce(unit, '') END AS addr_key
                       FROM (SELECT *, NULL::DATE AS first_seen, NULL::VARCHAR AS addr_key FROM allv)""")
        parts = [r[0] for r in con.execute("SELECT DISTINCT coalesce(strftime(date, '%Y-%m'), 'nodate') FROM addv").fetchall()]
        where = lambda p: f"coalesce(strftime(date, '%Y-%m'), 'nodate') = '{p}'"
        order = 'zip, addr_key, date, rid, seen'
    else:
        parts = ['all']; where = lambda p: 'true'; order = 'rid, seen'
    od = os.path.join(out, dataset, market); os.makedirs(od, exist_ok=True)
    written = []
    for p in parts:
        cnt = con.execute(f"SELECT count(*) FROM allv WHERE {where(p)}").fetchone()[0]
        # rough split so no file passes 64 MB: about 1.5M event rows per part
        nparts = max(1, -(-cnt // (1_500_000 if event else 2_500_000)))
        for i in range(nparts):
            stem = p if nparts == 1 else f'{p}-p{i}'
            name = stem + '.parquet'
            path = os.path.join(od, name)
            con.execute(f"""COPY (SELECT * FROM allv WHERE {where(p)} ORDER BY {order} LIMIT {cnt // nparts + nparts} OFFSET {i * (cnt // nparts + nparts)})
                            TO '{path}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)""")
            e = stats(con, path, event)
            h = sha(path); final = f'{stem}.{h[:12]}.parquet'  # content-named, immutable once uploaded
            os.replace(path, os.path.join(od, final))
            e.update(path=f'{dataset}/{market}/{final}', dataset=dataset, market=market, partition=p,
                     bytes=os.path.getsize(os.path.join(od, final)), sha256=h)
            if e['bytes'] > MAX_FILE: print('[pd] WARN file over 64 MB', dataset, market)
            written.append(e)
    return written, {'rows_in': n, 'skipped': bad, 'new_versions': added, 'deleted': removed, 'split_ids': split, 'files': len(written)}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--in', dest='inp', required=True); ap.add_argument('--cache', default='cache'); ap.add_argument('--out', required=True)
    ap.add_argument('--seen', default=datetime.date.today().isoformat()); ap.add_argument('--only', default='')
    ap.add_argument('--backfill', action='store_true', help='rows are history imported now, not live pulls')
    ap.add_argument('--snapshot', default='', help='datasets pulled in full this run: records missing from the pull are marked deleted')
    a = ap.parse_args()
    import duckdb
    con = duckdb.connect(); con.execute("SET preserve_insertion_order = true; SET memory_limit = '5GB'")
    tmp = tempfile.mkdtemp(); manifest = {'built': a.seen, 'files': [], 'runs': {}, 'copied': []}
    only = set(x for x in a.only.split(',') if x)
    # store-level files (manifests, run logs, licence table) are kept as is under _root/all
    if not only or '_root' in only:
        for g in sorted(glob.glob(os.path.join(a.inp, '*')) + glob.glob(os.path.join(a.inp, '_*', '**', '*'), recursive=True)):
            if not os.path.isfile(g): continue
            rel = os.path.relpath(g, a.inp); h = sha(g); name = canon.meta_name(rel, h)
            dst = os.path.join(a.out, '_root', 'all', name); os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copyfile(g, dst)
            manifest['files'].append({'path': f'_root/all/{name}', 'dataset': '_root', 'market': 'all', 'partition': 'meta:' + rel,
                                      'bytes': os.path.getsize(dst), 'sha256': h})
    for dsd in sorted(glob.glob(os.path.join(a.inp, '*'))):
        dataset = os.path.basename(dsd)
        if not os.path.isdir(dsd) or dataset.startswith(('_', '.')): continue
        for mkd in sorted(glob.glob(os.path.join(dsd, '*'))):
            market = os.path.basename(mkd)
            if only and f'{dataset}/{market}' not in only and dataset not in only: continue
            if os.path.isfile(mkd):  # a file directly in a dataset dir (e.g. inputs/metro-state.json): store-level meta
                if not only or dataset in only:
                    rel = os.path.relpath(mkd, a.inp); h = sha(mkd); name = canon.meta_name(rel, h)
                    dst = os.path.join(a.out, '_root', 'all', name); os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copyfile(mkd, dst)
                    manifest['files'].append({'path': f'_root/all/{name}', 'dataset': '_root', 'market': 'all', 'partition': 'meta:' + rel,
                                              'bytes': os.path.getsize(dst), 'sha256': h})
                continue
            files = sorted(f for f in glob.glob(os.path.join(mkd, '*.ndjson.gz')) if not empty(f))
            # everything that isn't row data (state.json, GeoJSON areas, source PDFs) is stored as is, content-named
            for root, _, fs in os.walk(mkd):
                for fn in sorted(fs):
                    g = os.path.join(root, fn); rel = os.path.relpath(g, mkd)
                    if rel.endswith('.ndjson.gz') and os.sep not in rel and not empty(g): continue
                    if only and f'{dataset}/{market}' not in only and dataset not in only: continue
                    h = sha(g); name = canon.meta_name(rel, h)
                    dst = os.path.join(a.out, dataset, market, name); os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copyfile(g, dst)
                    manifest['files'].append({'path': f'{dataset}/{market}/{name}', 'dataset': dataset, 'market': market,
                                              'partition': 'meta:' + rel, 'bytes': os.path.getsize(dst), 'sha256': h})
            # reference inputs hold several tables per market: one dataset per file stem
            groups = {}
            if dataset == 'inputs':
                for f in files: groups.setdefault(os.path.basename(f).split('.')[0], []).append(f)
            else:
                groups[dataset] = files
            for ds, fs in groups.items():
                if not fs: continue
                snap = ds in set(x for x in a.snapshot.split(',') if x) and ds not in canon.EVENT
                w, run = build_one(con, ds, market, fs, a.cache, a.out, a.seen, tmp, a.backfill, dataset, snap)
                manifest['files'] += w; manifest['runs'][f'{ds}/{market}'] = run
                print('[pd]', ds, market, json.dumps(run), flush=True)
    json.dump(manifest, open(os.path.join(a.out, 'manifest.json'), 'w'), indent=1, default=str)
    shutil.rmtree(tmp, ignore_errors=True)

if __name__ == '__main__':
    main()
