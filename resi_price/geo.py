"""지번 주소 파싱, 카카오 지오코딩(PNU), 반경 안 시군구, 필지 좌표 캐시."""
import math, os, re, threading
from concurrent.futures import ThreadPoolExecutor
from curl_cffi import requests as cr
from . import net

_KEYFILE = os.path.join(net.ROOT, "sgis", "api_key", "kakao_key.txt")
_LOTGEO = os.path.join(net.CACHE, "lotgeo.json")
_lock = threading.Lock()


def _headers():
    key = os.environ.get("KAKAO_REST_KEY") or (open(_KEYFILE, encoding="utf-8").read().strip() if os.path.exists(_KEYFILE) else "")
    if not key:
        raise RuntimeError("카카오 REST 키가 없습니다 (환경변수 KAKAO_REST_KEY 또는 sgis/api_key/kakao_key.txt)")
    return {"Authorization": "KakaoAK " + key}


def hav(a, b, c, d):
    R = 6371000
    p1, p2 = math.radians(a), math.radians(c)
    x = math.sin(math.radians(c - a) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(d - b) / 2) ** 2
    return 2 * R * math.asin(math.sqrt(x))


_SIDO = {"경상남도": "경남", "경상북도": "경북", "충청남도": "충남", "충청북도": "충북", "전라남도": "전남", "전라북도": "전북"}
SIDOS = ["서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"]


def sido_of(addr):
    """주소 첫 토큰 → 시도 약칭('경상남도'→'경남', '전북특별자치도'→'전북', '서울특별시'→'서울')."""
    t = (addr or "").split()[0] if (addr or "").split() else ""
    return _SIDO.get(t, t[:2])


_LOT = re.compile(r"^(산)?(\d+)(?:-(\d+))?(?:번지)?$")
_ADMIN = re.compile(r"(시|도|군|구|읍|면|동|리|가)$")


def parse_address(text):
    """'서울 동작구 사당동 105, 305동 15층1507호 (…)' → 지번까지의 검색어 + 동/층/호.

    층·호는 **지번 뒤 나머지**에서만 찾는다(지번 숫자가 층에 붙는 오탐 방지).
    """
    t = re.sub(r"\([^)]*\)", " ", text).replace(",", " ")
    toks = t.split()
    head, lot_i, san = [], None, False
    for i, k in enumerate(toks):
        if k == "산" and i + 1 < len(toks) and re.match(r"^\d", toks[i + 1]):
            san = True
            continue
        m = _LOT.match(k)
        if m and head and _ADMIN.search(head[-1]):
            lot = ("산 " if (m.group(1) or san) else "") + m.group(2) + ("-" + m.group(3) if m.group(3) else "")
            lot_i = i
            break
        head.append(k)
    if lot_i is None:
        return {"query": text.strip(), "lot": None, "dong": None, "floor": None, "ho": None}
    rest = " ".join(toks[lot_i + 1:])
    rest = re.sub(r"외\s*\d+\s*필지", " ", rest)
    ho = re.search(r"((?:B|b|지하)?\d+(?:-\d+)?)\s*호", rest)
    fl = re.search(r"(지하|지)?\s*(?:제\s*)?(\d+)\s*층", rest)
    dg = re.search(r"(?:제\s*)?([A-Za-z가-힣0-9]+)\s*동(?![가-힣])", rest)
    ho_s = ho.group(1) if ho else None
    if ho_s and "-" in ho_s:          # '102-2001호' = 102동 2001호
        a, b = ho_s.split("-", 1)
        ho_s = b
        dg_s = a
    else:
        dg_s = dg.group(1) if dg else None
    return {"query": " ".join(head + [lot]), "lot": lot, "dong": dg_s,
            "floor": (("-" if fl.group(1) else "") + fl.group(2)) if fl else None, "ho": ho_s}


def geocode(query):
    x = cr.get("https://dapi.kakao.com/v2/local/search/address.json", params={"query": query}, headers=_headers(), timeout=20).json()
    docs = [d for d in x.get("documents", []) if d.get("address") and d["address"].get("main_address_no")]
    if not docs:
        return None
    d = docs[0]
    ad = d["address"]
    pnu = "%s%s%04d%04d" % (ad["b_code"], "2" if ad.get("mountain_yn") == "Y" else "1", int(ad["main_address_no"]), int(ad.get("sub_address_no") or 0))
    return {"lat": float(d["y"]), "lng": float(d["x"]), "b_code": ad["b_code"], "pnu": pnu, "addr": ad["address_name"],
            "sido": ad["region_1depth_name"], "sgg": ad["region_2depth_name"], "dong": ad["region_3depth_name"],
            "main": int(ad["main_address_no"]), "sub": int(ad.get("sub_address_no") or 0), "n": len(docs)}


def dongs_within(lat, lng, radius):
    """중심+반경 원 위 16점의 법정동 코드(10자리). 중심 동이 첫 번째."""
    pts = [(lat, lng)]
    for r in (radius, radius / 2):
        for k in range(8):
            a = math.radians(45 * k)
            pts.append((lat + r * math.cos(a) / 111320, lng + r * math.sin(a) / (111320 * math.cos(math.radians(lat)))))
    out = []
    h = _headers()
    for la, lo in pts:
        try:
            j = cr.get("https://dapi.kakao.com/v2/local/geo/coord2regioncode.json", params={"x": lo, "y": la}, headers=h, timeout=20).json()
        except Exception:
            continue
        for d in j.get("documents", []):
            if d.get("region_type") == "B" and d["code"] not in out:
                out.append(d["code"])
    return out


def sggs_within(lat, lng, radius):
    """반경에 걸치는 시군구(5자리). 중심 시군구가 첫 번째."""
    return list(dict.fromkeys(c[:5] for c in dongs_within(lat, lng, radius)))


def geocode_lots(keys):
    """keys: '시군구 전체명 번지' 문자열들 → {key: (lat,lng) | None}. 영구 캐시."""
    cache = net.load(_LOTGEO, {})
    todo = [k for k in dict.fromkeys(keys) if k not in cache]
    if todo:
        h = _headers()

        def one(k):
            for _ in range(2):
                try:
                    j = cr.get("https://dapi.kakao.com/v2/local/search/address.json", params={"query": k}, headers=h, timeout=20).json()
                    if "documents" not in j:      # 한도·키 오류는 캐시에 넣지 않는다
                        return k, "ERR"
                    d = j["documents"]
                    return k, ([float(d[0]["y"]), float(d[0]["x"])] if d else None)
                except Exception:
                    pass
            return k, "ERR"

        with ThreadPoolExecutor(6) as ex:
            for k, v in ex.map(one, todo):
                if v != "ERR":
                    cache[k] = v
        with _lock:
            net.save(_LOTGEO, cache)
    return {k: cache.get(k) for k in keys}
