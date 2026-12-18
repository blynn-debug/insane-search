"""공통: 캐시 경로, curl_cffi 세션, insane-search 엔진 폴백."""
import json, os, sys, time, datetime, urllib.parse
from curl_cffi import requests as cr

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CACHE = os.path.join(HERE, ".cache")
os.makedirs(CACHE, exist_ok=True)


def today():
    return datetime.date.today()


def load(path, default=None):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def session():
    return cr.Session(impersonate="chrome")


def engine_get_json(url, params=None):
    """curl_cffi 직접 호출이 막혔을 때 insane-search 엔진의 fetch 격자로 한 번 더 시도한다(GET 전용)."""
    p = os.path.join(ROOT, "skills", "insane-search")
    if p not in sys.path:
        sys.path.insert(0, p)
    try:
        from engine import fetch
    except Exception:
        return None
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    try:
        r = fetch(url, enable_playwright=False, enable_markdown=False, enable_extraction=False, max_attempts=6)
        return json.loads(r.content) if r.ok else None
    except Exception:
        return None


def get_json(sess, url, params=None, headers=None, tries=3, pause=1.5):
    err = None
    for _ in range(tries):
        try:
            r = sess.get(url, params=params, headers=headers, timeout=30)
            if r.status_code == 200:
                return r.json()
            err = "status %s" % r.status_code
            if r.status_code == 404:
                break
        except Exception as e:
            err = str(e)[:120]
        time.sleep(pause)
    j = engine_get_json(url, params)
    if j is not None:
        return j
    raise RuntimeError("GET 실패 %s (%s)" % (url, err))
