"""Private storage: release assets and the catalog branch on the private repo, through PRIVATE_STORE_TOKEN.

Nothing here prints rows, URLs with tokens or file contents: only counts and names."""
import json, os, subprocess, time, urllib.error, urllib.parse, urllib.request

REPO = os.environ.get('PRIVATE_STORE_REPO', 'rludwick/permitdrop-lake')
CATALOG_BRANCH = 'lake/catalog'
API = 'https://api.github.com'

def _token():
    t = os.environ.get('PRIVATE_STORE_TOKEN')
    if not t: raise SystemExit('[pd] PRIVATE_STORE_TOKEN is not set')
    return t

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None

def api(method, url, data=None, headers=None, raw=False, tries=4):
    url = url if url.startswith('http') else API + url
    h = {'Authorization': f'Bearer {_token()}', 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
    h.update(headers or {})
    body = data if isinstance(data, (bytes, type(None))) else json.dumps(data).encode()
    for i in range(tries):
        req = urllib.request.Request(url, data=body, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                b = r.read(); return b if raw else (json.loads(b) if b else None)
        except urllib.error.HTTPError as e:
            if e.code == 404 and method == 'GET': return None
            if e.code in (500, 502, 503, 504, 429) and i < tries - 1: time.sleep(5 * (i + 1)); continue
            raise SystemExit(f'[pd] GitHub API {method} {urllib.parse.urlparse(url).path} failed: HTTP {e.code}')
        except urllib.error.URLError:
            if i < tries - 1: time.sleep(5 * (i + 1)); continue
            raise

def tag_for(dataset, market): return f'lake-{dataset}--{market}'

def release(dataset, market, create=True):
    tag = tag_for(dataset, market)
    r = api('GET', f'/repos/{REPO}/releases/tags/{tag}')
    if r is None and create:
        r = api('POST', f'/repos/{REPO}/releases', {'tag_name': tag, 'name': tag, 'make_latest': 'false',
                'body': 'PermitDrop data lake files (private). Managed by permitdrop-data workflows.'})
    return r

def assets(rel):
    out, page = [], 1
    while True:
        b = api('GET', f"/repos/{REPO}/releases/{rel['id']}/assets?per_page=100&page={page}")
        out += b or []
        if not b or len(b) < 100: return out
        page += 1

def upload(rel, path, name):
    existing = {a['name']: a for a in assets(rel)}
    if name in existing: return existing[name]  # content-named: same name = same bytes
    with open(path, 'rb') as f: data = f.read()
    url = rel['upload_url'].split('{')[0] + '?name=' + urllib.parse.quote(name)
    return api('POST', url, data, {'Content-Type': 'application/octet-stream'})

def delete_asset(asset_id): api('DELETE', f'/repos/{REPO}/releases/assets/{asset_id}')

def download(asset_id, dst):
    req = urllib.request.Request(f'{API}/repos/{REPO}/releases/assets/{asset_id}',
                                 headers={'Authorization': f'Bearer {_token()}', 'Accept': 'application/octet-stream'})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=300) as r: data = r.read()
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 307): raise SystemExit(f'[pd] download failed: HTTP {e.code}')
        with urllib.request.urlopen(e.headers['Location'], timeout=600) as r: data = r.read()  # signed URL, no auth header
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, 'wb') as f: f.write(data)

def git_url(): return f'https://x-access-token:{_token()}@github.com/{REPO}.git'

def checkout_catalog(dst):
    """Shallow clone of the private catalog branch (created empty if missing)."""
    r = subprocess.run(['git', 'clone', '-q', '--depth', '1', '-b', CATALOG_BRANCH, git_url(), dst], capture_output=True)
    if r.returncode != 0:
        os.makedirs(dst, exist_ok=True)
        for c in (['git', 'init', '-q', '-b', CATALOG_BRANCH], ['git', 'remote', 'add', 'origin', git_url()]):
            subprocess.run(c, cwd=dst, check=True, capture_output=True)
    return dst

def push_catalog(dst, message):
    run = lambda *c: subprocess.run(list(c), cwd=dst, capture_output=True)
    run('git', 'add', '-A')
    if run('git', 'diff', '--cached', '--quiet').returncode == 0: return False
    run('git', '-c', 'user.name=permitdrop-data', '-c', 'user.email=noreply@users.noreply.github.com', 'commit', '-q', '-m', message)
    for i in range(5):
        if run('git', 'push', '-q', 'origin', f'HEAD:{CATALOG_BRANCH}').returncode == 0: return True
        run('git', 'pull', '-q', '--rebase', 'origin', CATALOG_BRANCH); time.sleep(3 * (i + 1))
    raise SystemExit('[pd] catalog push failed')

def catalog_path(root, dataset, market): return os.path.join(root, 'files', dataset, f'{market}.json')

def load_entries(root, dataset, market):
    p = catalog_path(root, dataset, market)
    return json.load(open(p)) if os.path.exists(p) else {'dataset': dataset, 'market': market, 'files': [], 'superseded': []}

def fetch_current(root, dataset, market, cache):
    """Download the current files of one dataset/market into cache/<dataset>/<market>/ (sha-checked)."""
    cat = load_entries(root, dataset, market); rel = release(dataset, market, create=False)
    if not rel or not cat['files']: return 0
    by_name = {a['name']: a for a in assets(rel)}
    import hashlib
    n = 0
    for e in cat['files']:
        name = os.path.basename(e['path']); dst = os.path.join(cache, dataset, market, name)
        if not os.path.exists(dst):
            if name not in by_name: raise SystemExit(f'[pd] missing asset {dataset}/{market}/{name}')
            download(by_name[name]['id'], dst)
        if hashlib.sha256(open(dst, 'rb').read()).hexdigest() != e['sha256']: raise SystemExit(f'[pd] sha mismatch {dataset}/{market}/{name}')
        n += 1
    return n
