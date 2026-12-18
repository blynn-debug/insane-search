"""탱크옥션 낙찰 사례로 주변(반경 1km·최근 3년) 낙찰가율을 낸다.

목록 API(AuctList)에 좌표(x,y)·전용면적·낙찰가·감정가가 다 있어 시도×용도 단위로 한 번 받아 캐시한다.
인증은 tank-watch/session.py 가 전담(환경변수 TANK_WATCH_DIR 로 위치 지정 가능).

  py -3.14 -X utf8 -m resi_price.tank "C:\\...\\목록.xlsx" [--sido 서울 경기]    # 엑셀 물건 전체의 주변 낙찰 통계 계산
"""
import argparse, datetime, os, re, statistics, sys, time
from collections import Counter
from . import net, geo

SI = {"서울": 11, "부산": 26, "대구": 27, "인천": 28, "광주": 12, "대전": 30, "울산": 31, "세종": 36, "경기": 41,
      "강원": 51, "충북": 43, "충남": 44, "전북": 52, "전남": 12, "경북": 47, "경남": 48, "제주": 50}
GROUPS = {  # 용도 묶음 → 탱크옥션 cat3
    "아파트": [201013], "빌라": [201014, 201015, 201022], "오피스텔": [201020, 201111],
    "단독": [201010], "다가구": [201011], "상가주택": [201018],
}
SHARE = {12, 15, 16, 18, 20, 21, 22, 23}       # 지분매각 dpsl_dvsn
_DIR = os.path.join(net.CACHE, "tank")
_mem = {}


def group_of(typ):
    t = typ or ""
    if "아파트" in t:
        return "아파트"
    if "오피스텔" in t:
        return "오피스텔"
    if re.search(r"다세대|연립|도시형", t):
        return "빌라"
    if "다가구" in t:
        return "다가구"
    if "상가주택" in t:
        return "상가주택"
    if "단독" in t:
        return "단독"
    return None


def _room(ex):
    return "원룸" if ex <= 23.24 else "투룸" if ex <= 35 else "쓰리룸"


def sold(sido, group, years=3):
    """시도·용도 묶음의 최근 N년 낙찰 건(지분 제외). 하루 캐시."""
    key = "%s_%s_%d" % (sido, group, years)
    if key in _mem:
        return _mem[key]
    path = os.path.join(_DIR, key + ".json")
    j = net.load(path)
    if j and j["downloaded_at"] == net.today().isoformat():
        _mem[key] = j["rows"]
        return j["rows"]
    sys.path.insert(0, os.environ.get("TANK_WATCH_DIR", r"C:\Users\user\PycharmProjects\tank-watch"))
    from session import API, BASE, SessionLock, TankSession
    hdr = {"X-Requested-With": "XMLHttpRequest", "Referer": BASE + "/ca/caList.php"}
    t = net.today()
    bgn = t.replace(year=t.year - years) if (t.month, t.day) != (2, 29) else t - datetime.timedelta(days=365 * years)
    q = "&".join("chkCtgrsCd%%5B%%5D=%d" % c for c in GROUPS[group])
    rows, page = {}, 1
    with SessionLock():
        s = TankSession().ensure()
        while True:
            u = "%s/ca/AuctList.php?dataSize=100&pageNo=%d&stat=12&siCd=%d&bgnDt=%s&endDt=%s&%s" % (API, page, SI[sido], bgn, t, q)
            for a in range(3):
                x = s.get(u, headers=hdr, timeout=60)
                if x.status_code == 200:
                    break
                time.sleep(2 * (a + 1))
            else:
                raise RuntimeError("탱크옥션 목록 실패 HTTP %s (%s %s p%d)" % (x.status_code, sido, group, page))
            d = x.json()
            items = d.get("items") or []
            for i in items:
                # 기간 필터가 조용히 무시되면 2005년부터 온다 → 날짜를 로컬에서 다시 검사
                if not i.get("sucb_amt") or not i.get("apsl_amt") or not i.get("x") or (i.get("bid_dt") or "") < bgn.isoformat():
                    continue
                if i.get("dpsl_dvsn") in SHARE or i.get("cat3") not in GROUPS[group]:
                    continue
                rows[(i["spt"], i["sn1"], i["sn2"], i["pn"])] = {
                    "case": "%s타경%s" % (i["sn1"], i["sn2"]), "dt": i["bid_dt"], "adrs": i.get("regn_adrs") or i.get("adrs"),
                    "ex": float(i.get("bldg_sqm") or 0), "apsl": int(i["apsl_amt"]), "sucb": int(i["sucb_amt"]),
                    "fb": i.get("fb_cnt"), "lat": float(i["y"]), "lng": float(i["x"]), "pnu": str(i.get("lst_pnu") or "")}
            if page * 100 >= int(d.get("totalCount") or 0) or not items:
                break
            page += 1
            time.sleep(0.3)
    out = list(rows.values())
    net.save(path, {"downloaded_at": t.isoformat(), "rows": out})
    _mem[key] = out
    return out


def _key(a):
    return re.sub(r"\s+", "", re.sub(r"^(서울|경기|인천|부산|대구|광주|대전|울산|세종|강원|충북|충남|전북|전남|경북|경남|제주)\S*", r"\1", a or ""))


def nearby(sido, group, lat, lng, area=None, pnu=None, addr=None, radius=1000, years=3, own_case=None):
    """낙찰 사례 통계. ① 같은 지번(다른 층·호 포함) 낙찰이 있으면 그것만으로 낸다.
    ② 없으면 반경 안 같은 용도 — 집합건물은 같은 룸 구분·전용 ±20% 우선, 3건 미만이면 용도 전체."""
    box = radius / 111320 * 1.3
    cand = []
    for r in sold(sido, group, years):
        if abs(r["lat"] - lat) > box or abs(r["lng"] - lng) > box * 1.4:
            continue
        if not 0.1 <= r["sucb"] / r["apsl"] <= 2:        # 낙찰가율 10% 미만·200% 초과는 입력 오류·특수물건으로 보고 제외
            continue
        d = geo.hav(lat, lng, r["lat"], r["lng"])
        if d <= radius:
            cand.append(dict(r, dist=round(d)))
    res = {"n": 0, "basis": ""}
    if not cand:
        return res
    ak = _key(addr)
    same = sorted([r for r in cand if (pnu and r["pnu"] == pnu) or (ak and _key(r["adrs"]) == ak)], key=lambda r: r["dt"], reverse=True)
    use, basis = cand, "같은 용도 전체"
    if same:
        use, basis = same, "동일 지번"
    elif area and group in ("아파트", "빌라", "오피스텔"):
        sim = [r for r in cand if r["ex"] and _room(r["ex"]) == _room(area) and area * 0.8 <= r["ex"] <= area * 1.2]
        if len(sim) >= 3:
            use, basis = sim, "같은 룸 구분·전용 ±20%"
    rates = [r["sucb"] / r["apsl"] for r in use]
    res.update(n=len(use), basis=basis, rate=round(statistics.median(rates) * 100, 1), latest=max(r["dt"] for r in use),
               rate_lo=round(min(rates) * 100, 1), rate_hi=round(max(rates) * 100, 1))
    if area and basis != "같은 용도 전체" and group in ("아파트", "빌라", "오피스텔") and all(r["ex"] for r in use):
        res["amt"] = int(round(statistics.median(r["sucb"] / r["ex"] for r in use) * area))
    if same:
        res["same"] = ["%s %s%s %.1f㎡ 낙찰 %s원(%.0f%%)" % (r["dt"], r["case"], "(본건)" if r["case"] == own_case else "", r["ex"], format(r["sucb"], ","), r["sucb"] / r["apsl"] * 100) for r in same[:3]]
        res["same_n"] = len(same)
    return res


def main():
    from .batch_xlsx import load_items
    import openpyxl
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("xlsx")
    ap.add_argument("--sido", nargs="+", default=["서울", "경기"])
    a = ap.parse_args()
    if a.sido == ["전국"]:
        a.sido = geo.SIDOS
    items = load_items(openpyxl.load_workbook(a.xlsx, read_only=True), a.sido)
    path = os.path.join(net.CACHE, "batch", os.path.splitext(os.path.basename(a.xlsx))[0] + "_tank.json")
    st = net.load(path, {})
    todo = [(k, it) for k, it in items.items() if geo.sido_of(it["addr"]) in a.sido]
    print("대상 %d건" % len(todo), Counter(group_of(it["typ"]) for _, it in todo).most_common(), flush=True)
    for n, (k, it) in enumerate(todo):
        rec = st.get(k) or {}
        if rec.get("date") == net.today().isoformat() and rec.get("v") == 4:
            continue
        grp = group_of(it["typ"])
        if "lat" not in rec or (rec.get("lat") and "addr" not in rec):
            g = None
            for _ in range(3):
                try:
                    g = geo.geocode(geo.parse_address(it["addr"])["query"])
                    break
                except Exception:
                    time.sleep(2)
            rec.update(lat=g["lat"], lng=g["lng"], pnu=g["pnu"], addr=g["addr"]) if g else rec.update(lat=None)
        if not grp or not rec.get("lat"):
            rec.update(date=net.today().isoformat(), stat={"n": 0, "basis": "용도 미분류" if not grp else "좌표 없음"})
        else:
            rec.update(date=net.today().isoformat(), stat=nearby(geo.sido_of(it["addr"]), grp, rec["lat"], rec["lng"], it["area"], rec.get("pnu"), rec.get("addr"), own_case=k.split("|")[0]))
        rec["v"] = 4
        st[k] = rec
        if n % 200 == 0:
            net.save(path, st)
            print(n, it["addr"][:30], rec["stat"], flush=True)
    net.save(path, st)
    S = [v["stat"] for v in st.values()]
    print("낙찰 사례 있음 %d / %d" % (sum(1 for s in S if s["n"]), len(S)))
    print("근거:", Counter(s["basis"] for s in S).most_common())
    print("건수 분포:", Counter(min(s["n"] // 10 * 10, 50) for s in S).most_common())
    rates = sorted(s["rate"] for s in S if s["n"])
    if rates:
        print("낙찰가율 중앙값 분포: 최소 %.1f / 25%% %.1f / 중앙 %.1f / 75%% %.1f / 최대 %.1f" % (rates[0], rates[len(rates) // 4], rates[len(rates) // 2], rates[len(rates) * 3 // 4], rates[-1]))


if __name__ == "__main__":
    main()
