"""Run a step so that public logs only ever show our own count lines.

  python lake/safe_run.py <command> [args...]

Only lines starting with "[pd] " pass through, and even those are dropped if they look like an address, a lat/lon pair,
an email, a phone number or a URL with a query string. Everything else (tracebacks, library output) is counted, not
shown. A failure prints the exit code, the class of the last exception line and the last frame in our own code
(file:line). For DuckDB parser/binder/catalog errors, whose text is only our own SQL, it also prints the message's
first line with every quoted literal replaced by <q>; other messages (which can quote data values) are never shown."""
import re, subprocess, sys

BAD = re.compile(r'(https?://\S*\?|\b\d{1,6}\s+[NSEW]?\s*[A-Z0-9][A-Z0-9 ]{2,}\b(ST|AVE|RD|DR|BLVD|LN|CT|PL|WAY|PKWY|CIR|TER)\b|'
                 r'-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}|[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|\(?\b\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b|'
                 r'(token|secret|key|password)\s*[=:])', re.I)
EXC = re.compile(r'^([A-Za-z_][A-Za-z0-9_.]*(Error|Exception|Exit|Interrupt))\b')
FRAME = re.compile(r'^\s*File "[^"]*/(lake|tests)/([A-Za-z0-9_]+\.py)", line (\d+), in ([A-Za-z0-9_<>]+)')
SQLERR = re.compile(r'^_?duckdb\.(ParserException|BinderException|CatalogException): (.*)$')

def redact_sql(msg):
    msg = re.sub(r"'[^']*'", '<q>', msg)
    msg = re.sub(r'"([^"]{0,40})"', lambda m: '"' + m.group(1) + '"' if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_ ]*', m.group(1)) else '<q>', msg)
    msg = re.sub(r'\d{3,}', '<n>', msg)
    return msg[:200]

def main():
    p = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    hidden = 0; last_exc = None; frame = None; sqlmsg = None
    for line in p.stdout:
        line = line.rstrip('\n')
        m = EXC.match(line.strip())
        if m: last_exc = m.group(1)
        f = FRAME.match(line)
        if f: frame = f'{f.group(2)}:{f.group(3)} {f.group(4)}'
        s = SQLERR.match(line.strip())
        if s: sqlmsg = redact_sql(s.group(2))
        if line.startswith('[pd] ') and not BAD.search(line[5:]):
            print(line, flush=True)
        else:
            hidden += 1
    rc = p.wait()
    if hidden: print(f'[pd] {hidden} other output lines hidden', flush=True)
    if rc != 0:
        print(f'[pd] step failed: exit {rc}' + (f' ({last_exc})' if last_exc else '') + (f' at {frame}' if frame else ''), flush=True)
        if sqlmsg and not BAD.search(sqlmsg): print(f'[pd] sql error: {sqlmsg}', flush=True)
    sys.exit(rc)

if __name__ == '__main__':
    main()
