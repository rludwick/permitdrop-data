import gzip, json, os, re, sys, tempfile, unittest
HERE = os.path.dirname(__file__); ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'lake'))
import canon, build

class Normalizer(unittest.TestCase):
    # frozen port of the private normAddress: these outputs must never change
    CASES = {'123 North Main Street, Oklahoma City, OK': ('123 N MAIN ST', None), '45 W 3rd Ave Apt 4B': ('45 W 3RD AVE', 'APT 4B'),
             'PO Box 3': (None, None), '12 Elm Ct #5': ('12 ELM CT #5', None), '7 S. Park Rd Unit 2': ('7 S PARK RD', 'UNIT 2'),
             '  9  east   boulevard  road ': ('9 E BLVD RD', None), '': (None, None)}
    def test_cases(self):
        for a, want in self.CASES.items(): self.assertEqual(canon.norm_address(a), want, a)

class Canon(unittest.TestCase):
    def test_person_columns_refused(self):
        c = canon.canon('acs', 'm', {'geoid': '1', 'vintage': '2022', 'owner_rate': 0.1, 'owner_name': 'X', 'contact_phone': '1'}, '2026-12-07')
        self.assertNotIn('owner_name', c['raw']); self.assertNotIn('contact_phone', c['raw']); self.assertIn('owner_rate', c['raw'])
    def test_volatile_fields_dont_make_versions(self):
        a = canon.canon('permits', 'm', {'id': '1', 'date': '2026-01-01', 'seen': '2026-12-01', ':updated_at': 'a'}, 'x')
        b = canon.canon('permits', 'm', {'id': '1', 'date': '2026-01-01', 'seen': '2026-12-07', ':updated_at': 'b'}, 'x')
        c = canon.canon('permits', 'm', {'id': '1', 'date': '2026-01-01', 'seen': '2026-12-07', 'status': 'Final'}, 'x')
        self.assertEqual(a['row_hash'], b['row_hash']); self.assertNotEqual(a['row_hash'], c['row_hash'])
    def test_raw_is_the_original_row(self):
        r = {'id': 'P1', 'date': '2026-10-02', 'okey': 'K1', 'tradeTags': ['plumbing'], 'latitude': 35.1}
        self.assertEqual(json.loads(canon.canon('permits', 'm', dict(r), 'x')['raw']), r)
    def test_asof(self):
        self.assertEqual(canon.canon('weather', 'm', {'date': '2015-01-01', 'station': 'S'}, 'x')['asof'], '2015-01-01')
        self.assertEqual(canon.canon('hmda', 'm', {'tract': '1', 'year': '2018', 'purpose': '32'}, 'x')['asof'], '2019-03-31')
        p = canon.canon('parcels', 'm', {'id': '1'}, 'x', True); self.assertIsNone(p['asof']); self.assertTrue(p['asof_pull'])
        self.assertEqual(canon.canon('311', 'm', {'id': '1', 'date': '2024-01-01', 'avail': '2024-01-02', 'avail_est': '2024-01-03'}, 'x')['asof'], '2024-01-02')
        self.assertIsNone(canon.canon('permits', 'm', {'id': '1', 'date': '2024-01-01', 'avail_est': 'issue day'}, 'x')['avail_est'])
        n = canon.canon('nfip-claims', 'm', {'id': '1', 'dateOfLoss': '2019-05-20'}, 'x'); self.assertIsNone(n['asof']); self.assertTrue(n['asof_pull'])
    def test_derived_flags_kept(self):
        r = canon.canon('sales', 'm', {'id': '1', 'date': '2024-01-01', 'buyer_type': 'llc', 'investor_buyer': 1, 'buyer_repeat_12m': 0,
                                       'buyer_name': 'X', 'entity_or_person_s_': 'Y'}, 'x')
        raw = json.loads(r['raw'])
        for k in ('buyer_type', 'investor_buyer', 'buyer_repeat_12m'): self.assertIn(k, raw)
        for k in ('buyer_name', 'entity_or_person_s_'): self.assertNotIn(k, raw)

class MetaNames(unittest.TestCase):
    def test_roundtrip(self):
        for rel in ['norman-pdf/May_2024_Report__0.pdf', 'state.json', 'a.b/c_d.geojson.gz', 'noext', '_manifests/x_y.json']:
            self.assertEqual(canon.meta_rel(canon.meta_name(rel, 'ab' * 32)), rel)
    def test_dated_ids(self):
        self.assertEqual(canon.canon('permits', 'new-york-ny', {'id': 'B1', 'date': '2024-01-02'}, 'x')['rid'], 'permits:new-york-ny:B1@2024-01-02')
        self.assertEqual(canon.canon('permits', 'other', {'id': 'B1', 'date': '2024-01-02'}, 'x')['rid'], 'permits:other:B1')

class NoIdRows(unittest.TestCase):
    def test_stable_ordinal_whatever_the_order(self):
        rows = [{'date': '2026-05-01', 'type': 'hail', 'value': 1.5}, {'date': '2026-05-01', 'type': 'hail', 'value': 1.75}]
        out = []
        for order in (rows, rows[::-1]):
            d = tempfile.mkdtemp(); f = os.path.join(d, 'in.ndjson.gz')
            with gzip.open(f, 'wt') as fo:
                for r in order: fo.write(json.dumps(r) + '\n')
            dst = os.path.join(d, 'out.ndjson.gz'); build.write_canon([f], 'storm', 'm', '2026-12-06', dst, True, 'storm')
            out.append(sorted((json.loads(l)['rid'], json.loads(l)['raw']) for l in gzip.open(dst, 'rt')))
        self.assertEqual(out[0], out[1]); self.assertEqual(len({r for r, _ in out[0]}), 2)
    def _rids(self, rows):
        d = tempfile.mkdtemp(); f = os.path.join(d, 'in.ndjson.gz')
        with gzip.open(f, 'wt') as fo:
            for r in rows: fo.write(json.dumps(r) + '\n')
        dst = os.path.join(d, 'out.ndjson.gz'); build.write_canon([f], 'storm', 'm', '2026-12-06', dst, True, 'storm')
        return {json.loads(l)['raw']: json.loads(l)['rid'] for l in gzip.open(dst, 'rt')}
    def test_rid_survives_a_new_row_in_the_group(self):
        a = {'date': '2026-05-01', 'type': 'hail', 'value': 1.5}; b = {'date': '2026-05-01', 'type': 'hail', 'value': 1.0}
        before = self._rids([a]); after = self._rids([a, b])
        k = json.dumps(a, separators=(',', ':')); self.assertEqual(before[k], after[k])
    def test_exact_duplicates_get_distinct_rids(self):
        a = {'date': '2026-05-01', 'type': 'hail', 'value': 1.5}
        d = tempfile.mkdtemp(); f = os.path.join(d, 'in.ndjson.gz')
        with gzip.open(f, 'wt') as fo: fo.write((json.dumps(a) + '\n') * 2)
        dst = os.path.join(d, 'out.ndjson.gz'); build.write_canon([f], 'storm', 'm', '2026-12-06', dst, True, 'storm')
        self.assertEqual(len({json.loads(l)['rid'] for l in gzip.open(dst, 'rt')}), 2)

class Workflows(unittest.TestCase):
    def setUp(self):
        d = os.path.join(ROOT, '.github', 'workflows')
        self.files = {f: open(os.path.join(d, f), encoding="utf-8").read() for f in os.listdir(d) if f.endswith(('.yml', '.yaml'))}
    def test_rules(self):
        for name, t in self.files.items():
            self.assertNotRegex(t, r'(?m)^\s*-?\s*uses:', f'{name}: no third-party actions (artifacts/cache would be public)')
            self.assertRegex(t, r'(?m)^permissions:\s*\n\s+contents: read\s*$', f'{name}: read-only GITHUB_TOKEN')
            on = re.search(r'(?ms)^on:\s*\n(.*?)^\S', t).group(1)
            keys = set(re.findall(r'(?m)^  ([a-z_]+):', on))
            self.assertTrue(keys <= {'workflow_dispatch', 'schedule'}, f'{name}: triggers {keys}')
            self.assertNotIn('set -x', t)
            for line in t.splitlines():
                if 'code/lake/' in line and '.py' in line and 'safe_run' not in line and 'test -n' not in line:
                    self.fail(f'{name}: step not wrapped by safe_run: {line.strip()}')

if __name__ == '__main__':
    unittest.main()
