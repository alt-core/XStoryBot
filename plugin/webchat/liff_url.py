import re
from urllib.parse import quote, urlsplit


_INVALID_PATH_CHAR = re.compile(r'[\s\\\x00-\x1f\x7f\ufeff]')


def relative_liff_path(value):
    """ルート相対参照から、ブラウザーでの照合に使うパスを得る。"""
    if not value.startswith('/') or value.startswith('//') or _INVALID_PATH_CHAR.search(value):
        return None
    segments = urlsplit(value).path[1:].split('/')
    path = []
    # ブラウザーと同様に、%2eを含むドット区間を解決し、空の区間は保つ。
    for i, segment in enumerate(segments):
        dots = segment.lower().replace('%2e', '.')
        if dots not in ('.', '..'):
            path.append(segment)
            continue
        if dots == '..' and path:
            path.pop()
        if i == len(segments) - 1:
            path.append('')
    try:
        return quote('/' + '/'.join(path), safe="!$%&'()*+,/:;=@[]|")
    except UnicodeEncodeError:
        return None


def matches_relative_liff_path(value, apps):
    path = relative_liff_path(value)
    if path is None:
        return False
    for app in apps.values():
        registered = relative_liff_path(app['url'])
        if registered is None:
            continue
        if path == registered:
            return True
        if app.get('match') == 'prefix':
            base = registered.removesuffix('/')
            if path == base or path.startswith(f'{base}/'):
                return True
    return False
