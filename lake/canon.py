"""Turn a pulled row (feed-store layout) into one canonical lake row.

Event datasets (permits, 311, code cases, ...) get typed query columns; reference tables (parcels, ACS, weather, ...)
keep their own columns. Every row also keeps `raw`, the original row exactly as pulled, so the private repo can rebuild
today's feed files byte for byte. All output goes to private storage only. Person-name columns are refused."""
import os, hashlib, json, re

EVENT = {'permits', '311', 'codecases', 'rodent', 'tradepermits', 'streetuse', 'garagesales', 'sales', 'okcsales',
         'storm', 'fema', 'fema-owners', 'violations', 'finals-events'}
# columns whose name says they hold a person: refused outright (QA also checks)
PERSON_COL = re.compile(r'(^|_)(owner|applicant|tenant|landlord|respondent|grantor|grantee|buyer|seller|contact|'
                        r'first_?name|last_?name|phone|email|mailing|entity_or_person)', re.I)
# derived 0/1 or category flags computed at pull time (no names in them): kept
PERSON_OK = {'owner_occupied', 'owner_rate', 'buyer_type', 'investor_buyer', 'buyer_repeat_12m'}
def person_cols(r): return [k for k in r if PERSON_COL.search(k) and k not in PERSON_OK]
EMAIL = re.compile(r'[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}', re.I)
PHONE = re.compile(r'\(?\b\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b')

# The private repo's address normalizer (data-sources/lib/util.js normAddress), ported rule for rule so joins match.
_REP = {'STREET': 'ST', 'AVENUE': 'AVE', 'ROAD': 'RD', 'DRIVE': 'DR', 'BOULEVARD': 'BLVD', 'LANE': 'LN', 'COURT': 'CT',
        'PLACE': 'PL', 'TERRACE': 'TER', 'PARKWAY': 'PKWY', 'CIRCLE': 'CIR', 'NORTH': 'N', 'SOUTH': 'S', 'EAST': 'E',
        'WEST': 'W'}
_UNIT = re.compile(r'\b(APT|UNIT|STE|SUITE|#)\s*\S+$')
def norm_address(a):
    if not a: return None, None
    s = re.sub(r'\s+', ' ', str(a).upper()).strip().split(',')[0]
    m = _UNIT.search(s); unit = m.group(0).strip() if m else None
    s = _UNIT.sub('', s).strip()
    s = re.sub(r'\b[A-Z]+\b', lambda w: _REP.get(w.group(0), w.group(0)), s).replace('.', '')
    return (s if re.match(r'^\d', s) else None), unit

def scrub(v):
    if isinstance(v, str):
        return PHONE.sub('[phone]', EMAIL.sub('[email]', v))
    return v

def first(r, *keys):
    for k in keys:
        v = r.get(k)
        if v not in (None, '', 'None'): return v
    return None

def num(v):
    try:
        x = float(v); return x if x == x and abs(x) < 1e15 else None
    except (TypeError, ValueError): return None

def day(v):
    if v in (None, ''): return None
    s = str(v)
    if re.fullmatch(r'\d{12,13}', s):  # epoch ms (ArcGIS)
        import datetime; return datetime.datetime.utcfromtimestamp(int(s) / 1000).strftime('%Y-%m-%d')
    return s[:10] if re.match(r'^\d{4}-\d{2}-\d{2}', s) else None

def zip5(v):
    m = re.match(r'^\s*(\d{5})', str(v or '')); return m.group(1) if m else None

LAKE_COLS = {'asof', 'rid', 'dataset', 'market', 'seen', 'first_seen', 'deleted', 'row_hash', 'raw', 'backfill', 'asof_pull', 'addr_key', 'prop_key'}
VOLATILE = {'seen', 'first_seen', 'row_hash', 'pulled_at', 'backfill', 'raw_seen'}
# sources whose id is reused for separate events (NYC DOB: each renewal/issuance keeps the job-permit id): rid = id@date
DATED_IDS = {('permits', 'new-york-ny')}

# meta files (state.json, GeoJSON, PDFs) are stored content-named: <escaped path>.<sha12>[.<ext>]
def _enc(rel): return re.sub(r'[_/]', lambda m: '_u' if m.group() == '_' else '_s', rel)
def _dec(s): return re.sub(r'_([us])', lambda m: '_' if m.group(1) == 'u' else '/', s)
def meta_name(rel, h):
    stem, ext = (_enc(rel.replace(os.sep, '/')).split('.', 1) + [''])[:2]
    return f'{stem}.{h[:12]}.{ext}' if ext else f'{stem}.{h[:12]}'
def meta_rel(name):
    m = re.match(r'^(.*)\.([0-9a-f]{12})(\.(.*))?$', name)
    return _dec(m.group(1) + ('.' + m.group(4) if m.group(4) else '')) if m else None

def row_hash(d):
    # our own pull stamps and the source's system fields (Socrata :id/:updated_at, @ fields) never make a new version
    body = {k: v for k, v in d.items() if k not in VOLATILE and not str(k).startswith((':', '@'))}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()[:16]

# per-dataset native id for reference tables (first present wins; else a hash of the row)
TABLE_ID = {'acs': ('geoid', 'vintage'), 'blockgroups': ('geoid',), 'weather': ('station', 'date'), 'hmda': ('tract', 'year', 'purpose'),
            'assessor-values': ('account_num', 'value_type'), 'okchomes': ('oid', 'account_num', 'building_num'),
            'okcparcels': ('oid', 'accountno', 'deed_year'), 'parcels': ('id',), 'nfip': ('id',), 'finals': ('id',),
            'tricounty-parcels-2021': ('OBJECTID_1',), 'parcels-2011-2021-remodel': ('OBJECTID',), 'nfip-claims': ('id',)}

# As-of date for rows that have no `avail` (audit v2 fix 4): the record's own event date where the dataset has one.
# None = a static snapshot (asof_pull), usable for any week and flagged as a known look-ahead, as today.
def _hmda(r):
    y = r.get('year'); return f'{int(y) + 1}-03-31' if str(y).isdigit() else None  # HMDA data come out about March of the next year
# NFIP claims are published long after the date of loss, so they get no event as-of (asof_pull, audit F)
ASOF = {'weather': lambda r: day(r.get('date')), 'hmda': _hmda}

def canon(dataset, market, r, seen_default, backfill=False):
    if not isinstance(r, dict): return None
    bad = person_cols(r)
    for k in bad: r.pop(k)
    original = dict(r)
    seen = day(r.get('seen')) or seen_default
    if dataset in EVENT:
        native = first(r, 'id', 'permitNumber')
        addr = first(r, 'address', 'addr')
        naddr = r.get('naddr') or norm_address(addr)[0]
        unit = norm_address(addr)[1]
        lat, lon = num(first(r, 'latitude', 'lat')), num(first(r, 'longitude', 'lon'))
        used = {'id', 'permitNumber', 'date', 'issueDate', 'applicationDate', 'avail', 'avail_est', 'status', 'permitType',
                'type', 'kind', 'workType', 'sub', 'description', 'desc', 'valuation', 'price', 'value', 'address', 'addr',
                'naddr', 'zip', 'latitude', 'lat', 'longitude', 'lon', 'parcelId', 'parcel', 'parcel_num', 'recordUrl',
                'link', 'ckey', 'cnamed', 'closed', 'closed_seen', 'seen', 'city', '_pt'}
        out = {
            'rid': f'{dataset}:{market}:{native}' + (f"@{day(first(r, 'date', 'issueDate')) or 'nodate'}" if (dataset, market) in DATED_IDS else ''),
            'dataset': dataset, 'market': market,
            'date': day(first(r, 'date', 'issueDate')), 'applied': day(r.get('applicationDate')),
            'avail': day(r.get('avail')), 'avail_est': day(r.get('avail_est')) if day(r.get('avail_est')) else None,
            'closed': day(r.get('closed')), 'closed_seen': day(r.get('closed_seen')),
            'status': first(r, 'status'), 'type_raw': first(r, 'permitType', 'type', 'kind'),
            'sub_raw': first(r, 'workType', 'sub'), 'description': first(r, 'description', 'desc'),
            'amount': num(first(r, 'valuation', 'price', 'value')),
            'address': addr, 'naddr': naddr, 'unit': unit, 'city_raw': first(r, 'city'),
            'zip': zip5(r.get('zip')), 'lat': lat, 'lon': lon,
            'parcel_id': first(r, 'parcelId', 'parcel', 'parcel_num'), 'link': first(r, 'recordUrl', 'link'),
            'contractor_key': first(r, 'ckey'), 'contractor_named': (str(r.get('cnamed')).lower() == 'true') if 'cnamed' in r else None,
            'raw': None,
            'seen': seen, 'deleted': False,
        }
        if not native:  # no source id: date+address+type; build.py adds a stable ordinal within the group
            out['_group'] = hashlib.sha256(f"{out['date']}|{naddr}|{out['type_raw']}".encode()).hexdigest()[:16]
            out['rid'] = None
    else:
        keys = TABLE_ID.get(dataset)
        native = '|'.join(str(r.get(k)) for k in keys) if keys and all(r.get(k) is not None for k in keys) else None
        if not native: native = row_hash(r)
        out = {'rid': f'{dataset}:{market}:{native}', 'dataset': dataset, 'market': market}
        out.update({k: v for k, v in r.items() if k not in LAKE_COLS and isinstance(v, (str, int, float, bool, type(None)))})
        out.update(seen=seen, deleted=False)
    original.pop('_pt', None)
    out['row_hash'] = row_hash(original)
    out['raw'] = json.dumps(original, separators=(',', ':'), ensure_ascii=False)
    out['backfill'] = bool(backfill)
    out['asof_pull'] = bool(backfill)  # status/closed on backfilled rows are as of the pull day
    a = day(original.get('avail')) or (ASOF[dataset](original) if dataset in ASOF else None)
    out['asof'] = a
    if a is None and dataset not in EVENT: out['asof_pull'] = True
    return out
