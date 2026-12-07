"""Write a short run report (step outcomes, file counts and sizes, QA summary; no rows) to the private
catalog at runs/<name>-<run id>.json, so results can be read without access to the Actions logs."""
import argparse, json, os, sys, datetime
sys.path.insert(0, os.path.dirname(__file__))
import store

ap = argparse.ArgumentParser()
ap.add_argument('--name', required=True); ap.add_argument('--out', default='out')
a = ap.parse_args()
rep = {'name': a.name, 'run': os.environ.get('GITHUB_RUN_ID'), 'sha': os.environ.get('GITHUB_SHA'),
       'at': datetime.datetime.utcnow().isoformat(timespec='seconds') + 'Z',
       'steps': json.loads(os.environ.get('OUTCOMES', '{}'))}
man = os.path.join(a.out, 'manifest.json'); qa = os.path.join(a.out, 'qa.json')
if os.path.exists(man):
    m = json.load(open(man)); by = {}
    for f in m.get('files', []):
        k = f"{f.get('dataset')}/{f.get('market')}"; b = by.setdefault(k, {'files': 0, 'rows': 0, 'bytes': 0})
        b['files'] += 1; b['rows'] += int(f.get('rows') or 0); b['bytes'] += int(f.get('bytes') or 0)
    rep['datasets'] = by
    rep['totals'] = {k: sum(v[k] for v in by.values()) for k in ('files', 'rows', 'bytes')}
if os.path.exists(qa):
    q = json.load(open(qa))
    rep['qa'] = {'held': q.get('held', []), 'fatal': q.get('fatal', []),
                 'problems': [{'path': r.get('path'), 'problems': r.get('problems')} for r in q.get('files', []) if r.get('problems')]}
root = store.checkout_catalog('report-catalog')
os.makedirs(os.path.join(root, 'runs'), exist_ok=True)
json.dump(rep, open(os.path.join(root, 'runs', f"{a.name}-{rep['run']}.json"), 'w'), indent=1)
store.push_catalog(root, f"report {a.name} {rep['run']}")
print(f"[pd] report written: {rep.get('totals', {})}")
