"""Tests for the fail-closed installer (no system changes)."""
import unittest
from pathlib import Path
from deploy.install_magicscore_nginx_guard import find_target

BASE = """# configuration file /etc/nginx/nginx.conf:
http {
    include /etc/nginx/conf.d/*.conf;
    include /etc/nginx/sites-enabled/*;
}
# configuration file /etc/nginx/sites-enabled/magicscore:
server {
    server_name magicscore.pro www.magicscore.pro;
    return 301 https://magicscore.pro$request_uri;
}
server {
    server_name magicscore.pro;
    location / {
        proxy_pass http://127.0.0.1:8001;
    }
    location /static/ {
        alias /opt/magicscore/static/;
    }
}
"""


class NginxGuardTests(unittest.TestCase):
    def test_targets_only_the_origin_proxy_not_https_redirect(self):
        path, start, end = find_target(BASE)
        self.assertEqual(path, Path("/etc/nginx/sites-enabled/magicscore"))
        site = BASE.split("# configuration file /etc/nginx/sites-enabled/magicscore:", 1)[1]
        self.assertIn("proxy_pass", site[start:end])

    def test_existing_limit_refuses_losing_inherited_policy(self):
        for directive in ("limit_req zone=existing burst=8;", "limit_conn other 6;",
                          "limit_req_status 503;", "limit_conn_dry_run on;"):
            with self.assertRaises(ValueError):
                find_target(BASE.replace("http {", "http {\n" + directive))

    def test_ambiguous_or_wrong_upstream_refused(self):
        for text in (BASE.replace("8001", "9999"), BASE + BASE,
                     BASE.replace("conf.d/*.conf", "conf.d/*.inc")):
            with self.assertRaises(ValueError):
                find_target(text)

    def test_comment_and_quoted_braces_do_not_break_selection(self):
        find_target(BASE.replace("location / {", 'location / {\n # }\n add_header X-Test "{ok}";'))

    def test_map_targets_only_tournaments_and_filtered_home(self):
        import re
        source = Path("deploy/nginx/magicscore-heavy-guard.conf").read_text()
        patterns = [line.split()[0][1:] for line in source.splitlines()
                    if line.strip().startswith("~")]
        def limited(path):
            return any(re.search(pattern, path) for pattern in patterns)
        for path in ("/tournaments/152/|date=2026-12-01", "/tournaments/152/|",
                     "/|date=2026-12-02", "/|%64ate=2026-12-01"):
            self.assertTrue(limited(path), path)
        for path in ("/|", "/match/123/|date=2026-12-02", "/player/280/|",
                     "/api/|date=2026-12-02", "/sitemap.xml|"):
            self.assertFalse(limited(path), path)
