"""Exercise Compose's static route offline, using only a temporary Unix socket."""
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from rep0rter.i18n import LANGUAGES, page_name


@pytest.mark.skipif(not (shutil.which('caddy') and shutil.which('curl')), reason='requires Caddy 2 and curl')
def test_caddy_reader_editions(tmp_path):
    root = tmp_path / 'site'
    for prefix in ('', 'posts/7/', 'sources/abc/', 'tags/地圖/'):
        (root / prefix).mkdir(parents=True)
        for language in LANGUAGES:
            (root / prefix / page_name(language)).write_text(prefix + language)
    (root / 'assets').mkdir()
    (root / 'assets/index.html').write_text('asset')
    (root / 'feed.xml').write_text('feed')

    config = (Path(__file__).parents[1] / 'Caddyfile').read_text()
    assert config.startswith(":80 {")
    config = config.replace(':80 {', ':80 {\n bind unix/./reader.sock', 1)
    config = config.replace('/data/site', './site').replace('accounts:8000', 'unix/./no-accounts.sock')
    (tmp_path / 'Caddyfile').write_text('{\n admin off\n}\n' + config)

    def get(path, expected, *, reader=True):
        response = subprocess.check_output(
            ['curl', '-q', '--noproxy', '*', '--unix-socket', './reader.sock', '--max-time', '3',
             '-siS', 'http://localhost' + path], cwd=tmp_path)
        headers, body = response.decode().split('\r\n\r\n', 1)
        assert headers.startswith('HTTP/1.1 200 ') and body == expected, path
        cache, = (line for line in headers.splitlines() if line.lower().startswith('cache-control:'))
        if reader:
            assert cache.lower() == 'cache-control: no-cache'
        return cache

    with subprocess.Popen([shutil.which('caddy'), 'run', '--config', 'Caddyfile'], cwd=tmp_path,
                          env={'HOME': str(tmp_path), 'GOMAXPROCS': '1'}) as server:
        try:
            deadline = time.monotonic() + 5
            while not (tmp_path / 'reader.sock').exists():
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            get('/?lang=ZH', 'zh-TW')
            get('/index.html?lang=zh-TW', 'zh-TW')
            get('/posts/7/index.html?q=abc&lang=JA&tag=x', 'posts/7/ja')
            get('/sources/abc/?lang=ko', 'sources/abc/ko')
            get('/tags/%E5%9C%B0%E5%9C%96/index.html?lang=ZH', 'tags/地圖/zh-TW')
            get('/?lang=JA&lang=KO', 'en')
            get('/?lang=EN', 'en')
            get('/?q=lang%3DJA&lang=ZH%2F..%2Fko', 'en')
            get('/index.ja.html?lang=KO', 'ja')
            asset_cache = get('/assets/index.html', 'asset', reader=False)
            assert get('/assets/index.html?lang=ZH', 'asset', reader=False) == asset_cache
            get('/feed.xml?lang=KO', 'feed')
            get('/', 'en')
        finally:
            server.terminate()
