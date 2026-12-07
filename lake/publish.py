"""Upload a build's files to the private repo's release assets and update the private catalog. Counts only in logs.

  python lake/publish.py <out dir> --catalog <catalog checkout> --run <run id>"""
import argparse, datetime, json, os, shutil, sys
sys.path.insert(0, os.path.dirname(__file__))
import store

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('out'); ap.add_argument('--catalog', required=True)
    ap.add_argument('--run', default='local'); ap.add_argument('--no-push', action='store_true')
    a = ap.parse_args()
    man = json.load(open(os.path.join(a.out, 'manifest.json')))
    qa = json.load(open(os.path.join(a.out, 'qa.json'))) if os.path.exists(os.path.join(a.out, 'qa.json')) else {}
    today = datetime.date.today().isoformat()
    groups = {}
    for e in man['files']: groups.setdefault((e['dataset'], e['market']), []).append(e)
    up = 0
    for (ds, mk), files in sorted(groups.items()):
        rel = store.release(ds, mk)
        for e in files:
            store.upload(rel, os.path.join(a.out, e['path']), os.path.basename(e['path'])); up += 1
        cat = store.load_entries(a.catalog, ds, mk)
        parts = {e['partition'] for e in files}
        for old in cat['files']:
            if old['partition'] in parts and old['path'] not in {e['path'] for e in files}:
                old['superseded_at'] = today; cat['superseded'].append(old)
        cat['files'] = [x for x in cat['files'] if x['partition'] not in parts] + [dict(e, uploaded=today, run=a.run) for e in files]
        cat['files'].sort(key=lambda x: x['partition'])
        p = store.catalog_path(a.catalog, ds, mk); os.makedirs(os.path.dirname(p), exist_ok=True)
        json.dump(cat, open(p, 'w'), indent=0, default=str)
    runs = os.path.join(a.catalog, 'runs'); os.makedirs(runs, exist_ok=True)
    json.dump({'run': a.run, 'day': today, 'build': man.get('runs', {}), 'qa': qa}, open(os.path.join(runs, f'{a.run}.json'), 'w'), indent=0, default=str)
    if not a.no_push: store.push_catalog(a.catalog, f'lake run {a.run}: {up} files')
    print(f'[pd] publish: {up} files in {len(groups)} dataset/market groups')

if __name__ == '__main__':
    main()
