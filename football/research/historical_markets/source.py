"""Official-source download cache. Network is explicit and separate from builds."""
import argparse
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import time
from urllib.parse import urljoin, urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError

ROOT = Path('research/sources/football_data')
BASE = 'https://www.football-data.co.uk/'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value, sort_keys=True, indent=2, allow_nan=False)+'\n')
    temp.replace(path)


def official(url):
    p = urlparse(url)
    if p.scheme != 'https' or p.hostname not in ('www.football-data.co.uk', 'football-data.co.uk'):
        raise ValueError('Only official Football-Data HTTPS URLs allowed')
    return url


class OfficialRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        official(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(relative, root=ROOT, refresh=False):
    url = official(urljoin(BASE, relative))
    path = Path(root)/urlparse(url).path.lstrip('/')
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError('Source path escapes cache')
    meta_path = path.with_suffix(path.suffix+'.metadata.json')
    previous = json.loads(meta_path.read_text()) if meta_path.exists() else None
    if previous and path.exists() and sha(path.read_bytes()) == previous['sha256'] and not refresh:
        return previous
    headers = {'User-Agent':'Magicscore-internal-research/1.0'}
    if previous and path.exists() and sha(path.read_bytes()) == previous['sha256']:
        if previous.get('etag'): headers['If-None-Match'] = previous['etag']
        if previous.get('last_modified'): headers['If-Modified-Since'] = previous['last_modified']
    try:
        with build_opener(OfficialRedirect()).open(Request(url, headers=headers), timeout=45) as response:
            official(response.url)
            data = response.read()
            meta = dict(url=url, retrieved_at=datetime.now(timezone.utc).isoformat(), bytes=len(data),
                        sha256=sha(data), etag=response.headers.get('ETag'),
                        last_modified=response.headers.get('Last-Modified'), path=str(path.relative_to(root)))
    except HTTPError as exc:
        if exc.code == 304 and previous:
            return previous
        raise
    if previous and path.exists():
        prior_data = path.read_bytes()
        prior_hash = sha(prior_data)
        # A corrupt current cache must never overwrite a valid archived version
        # under the checksum of the formerly valid file.
        if prior_hash == previous['sha256'] and prior_hash != meta['sha256']:
            old = Path(root)/'versions'/prior_hash/path.name
            old.parent.mkdir(parents=True, exist_ok=True); old.write_bytes(prior_data)
            write_json(old.with_suffix(old.suffix+'.metadata.json'), previous)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix+'.tmp'); temp.write_bytes(data); temp.replace(path)
    write_json(meta_path, meta)
    return meta


class Links(HTMLParser):
    def __init__(self):
        super().__init__(); self.links = []
    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            href = dict(attrs).get('href')
            if href: self.links.append(href)


def links(path):
    parser = Links(); parser.feed(Path(path).read_text(encoding='latin1'))
    return parser.links


def discover(root=ROOT):
    fetch('data.php', root)
    # Country links verified in the official data index; exclude unrelated site pages.
    names = ('englandm scotlandm germanym italym spainm francem netherlandsm belgiumm '
             'portugalm turkeym greecem argentina austria brazil china denmark finland '
             'ireland japan mexico norway poland romania russia sweden switzerland usa').split()
    advertised = {urlparse(urljoin(BASE, u)).path.lstrip('/') for u in links(Path(root)/'data.php')}
    countries = [n+'.php' for n in names if n+'.php' in advertised]
    entries = {}
    for country_page in countries:
        fetch(country_page, root)
        for link in links(Path(root)/country_page):
            path = urlparse(urljoin(BASE, link)).path.lstrip('/')
            m = re.fullmatch(r'mmz4281/(\d{4})/([A-Z][A-Z0-9]*)\.csv', path)
            if m:
                season, division = m.groups()
                entries[path] = dict(path=path, season=season, division=division, country_page=country_page,
                                     schema_family='EUROPEAN_SEASON_CSV')
            elif re.fullmatch(r'new/[A-Z]+\.csv', path):
                entries[path] = dict(path=path, season='MULTI_SEASON', division=Path(path).stem,
                                     country_page=country_page, schema_family='EXTRA_LEAGUE_CSV')
        time.sleep(.1)
    result = dict(discovered_at=datetime.now(timezone.utc).isoformat(), countries=countries,
                  files=[entries[k] for k in sorted(entries)])
    write_json(Path(root)/'discovery.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--discover', action='store_true')
    parser.add_argument('--download-discovered', action='store_true')
    parser.add_argument('--refresh', action='store_true')
    parser.add_argument('paths', nargs='*')
    args = parser.parse_args()
    if args.discover:
        result = discover(args.root)
        print(json.dumps(dict(country_pages=len(result['countries']), files=len(result['files']))))
    paths = args.paths
    if args.download_discovered:
        paths += [e['path'] for e in json.loads((args.root/'discovery.json').read_text())['files']]
    for i, path in enumerate(paths):
        meta = fetch(path, args.root, args.refresh)
        print(f"{i+1}/{len(paths)} {meta['path']} {meta['bytes']} {meta['sha256'][:12]}", flush=True)
        time.sleep(.1)


if __name__ == '__main__':
    main()
