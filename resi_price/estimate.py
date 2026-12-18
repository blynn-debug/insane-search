"""지번 주소 → 최근 N년 주거용 매매 실거래가(동일건물 → 면적환산 → 주변 대체)."""
import datetime, re, statistics
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from . import net, geo, disco, molit

TYPE_NM = {2: "연립다세대", 3: "아파트", 4: "오피스텔"}
KIND = {"빌라": 2, "연립": 2, "다세대": 2, "연립다세대": 2, "아파트": 3, "오피스텔": 4}
SOURCE = "molit"      # "disco" 면 국토부를 쓰지 않는다(일일 한도 회피). 주변 대체도 디스코 필지 실거래로 한다
DISCO_THREADS = 5     # 디스코 필지 동시 조회 수
DISCO_LOTS = 40       # 디스코 주변 대체에서 조회할 가까운 필지 수 상한
STAGES = [(500, 5), (1000, 5), (1000, 10), (2000, 5), (2000, 10), (2000, None)]   # (반경 m, 연식 ±년)


def room_class(ex):
    return "원룸" if ex <= 23.24 else "투룸" if ex <= 35 else "쓰리룸"


def _cutoff(years):
    t = net.today()
    try:
        return t.replace(year=t.year - years).strftime("%Y%m%d")
    except ValueError:                      # 2/29
        return (t - datetime.timedelta(days=365 * years)).strftime("%Y%m%d")


def _norm(s):
    return re.sub(r"[\s()\-·.,]|아파트$|빌라$", "", s or "")


def _prefer_brokered(ts, need=1):
    b = [t for t in ts if t.get("deal") != "직거래"]
    return b if len(b) >= need else ts


def _collapse_bundles(rows):
    """같은 필지·같은 날 3건 이상 = 일괄매매(매입임대 등). ㎡단가 중앙값 1건으로 접어 표본 쏠림을 막는다."""
    groups = {}
    for r in rows:
        groups.setdefault((r["region"], r["jb"], r["ymd"]), []).append(r)
    out = []
    for v in groups.values():
        if len(v) >= 3:
            m = sorted(v, key=lambda r: r["amt"] / r["ex"])[len(v) // 2]
            out.append(dict(m, name=m["name"] + "[일괄%d건]" % len(v)))
        else:
            out += v
    return out


def _pct(v, q):
    v = sorted(v)
    k = (len(v) - 1) * q
    f = int(k)
    return v[f] + (v[min(f + 1, len(v) - 1)] - v[f]) * (k - f)


def _same_building(g, raw, short, typ, cutoff, notes):
    """디스코(필지) + 국토부(번지·건물명) 합집합. 키=(계약일, 전용 0.1㎡, 층, 금액)."""
    merged = {}
    ds = [t for t in raw if not t["cancel"] and t["ymd"] >= cutoff]
    if any(t["type"] == typ for t in ds):
        ds = [t for t in ds if t["type"] == typ]
    for t in ds:
        merged[(t["ymd"], round(t["ex"], 1), t["floor"], t["amt"])] = dict(t)
    if SOURCE == "disco":
        return sorted(merged.values(), key=lambda t: t["ymd"], reverse=True)
    try:
        rows = molit.window_rows(g["b_code"][:5], molit.CAT[typ], cutoff)
        jb = "%d-%d" % (g["main"], g["sub"]) if g["sub"] else str(g["main"])
        dong = [r for r in rows if r["region"].endswith(g["dong"])]
        same = [r for r in dong if r["jb"] == jb]
        nm = _norm((short or {}).get("name"))
        if not same and len(nm) >= 3:
            # 같은 이름의 다른 건물이 흔하다(대광빌 등) → 좌표 150m 이내일 때만 같은 단지로 본다
            byname = [r for r in dong if _norm(r["name"]) == nm]
            pos = geo.geocode_lots([r["region"] + " " + r["jb"] for r in byname])
            same = [r for r in byname if pos.get(r["region"] + " " + r["jb"])
                    and geo.hav(g["lat"], g["lng"], *pos[r["region"] + " " + r["jb"]]) <= 150]
            if same:
                notes.append("국토부는 번지(%s)가 달라 건물명+150m 이내로 매칭" % same[0]["jb"])
        for r in same:
            k = (r["ymd"], round(r["ex"], 1), r["floor"], r["amt"])
            if k in merged:
                merged[k].update(deal=r["deal"], src="disco+molit")
            else:
                merged[k] = dict(r, src="molit")
    except molit.MolitError as e:
        notes.append(str(e))
        notes.append("MOLIT_FAIL")
    return sorted(merged.values(), key=lambda t: t["ymd"], reverse=True)


def _nearby(g, typ, area, build_yr, cutoff, radius, notes):
    """동일 유형·같은 룸 구분·전용 ±20%·연식 근접 거래를 반경을 넓혀가며 찾는다."""
    rc, cat = room_class(area), molit.CAT[typ]
    jb = "%d-%d" % (g["main"], g["sub"]) if g["sub"] else str(g["main"])
    rows_by_sgg, memo = {}, {}

    def within_disco(ring):
        """동별 최근거래 필지 중 같은 유형·가까운 순 DISCO_LOTS 개의 2년 매매를 모은다(반경과 무관하게 한 번만)."""
        if "all" not in memo:
            lots = {}
            for code in geo.dongs_within(g["lat"], g["lng"], min(radius, 1200)):
                try:
                    for l in disco.recent_lots(code):
                        if l["type"] == typ and l["pnu"] != g["pnu"]:
                            l = dict(l, dist=round(geo.hav(g["lat"], g["lng"], l["lat"], l["lng"])))
                            if l["dist"] <= radius:
                                lots[l["pnu"]] = l
                except Exception as e:
                    notes.append("디스코 동별 목록 실패: %s" % str(e)[:60])
            out = []
            near = sorted(lots.values(), key=lambda l: l["dist"])[:DISCO_LOTS]

            def one(l):
                try:
                    hit = [t for t in disco.lot_sales(l["pnu"], l["uuid"])["sales"]
                           if not t["cancel"] and t["ymd"] >= cutoff and t["type"] == typ
                           and room_class(t["ex"]) == rc and area * 0.8 <= t["ex"] <= area * 1.2]
                    yr = disco.lot_year(l["pnu"]) if hit else 0
                except Exception:
                    return []
                a_ = l["address"].split()
                return [{"region": " ".join(a_[:-1]), "jb": a_[-1] if a_ else "", "name": l["name"], "ex": t["ex"], "ymd": t["ymd"],
                         "amt": t["amt"], "floor": t["floor"], "yr": yr, "deal": "", "dist": l["dist"]} for t in hit]

            with ThreadPoolExecutor(DISCO_THREADS) as ex:      # 가까운 순 10필지씩 동시 조회, 표본이 모이면 중단
                for i in range(0, len(near), 10):
                    for rows in ex.map(one, near[i:i + 10]):
                        out += rows
                    if len(out) >= 10 and (not build_yr or sum(1 for r in out if r["yr"] and abs(r["yr"] - build_yr) <= 5) >= 5):
                        break
            memo["all"] = out
        return [r for r in memo["all"] if r["dist"] <= ring]

    def within(ring):
        if SOURCE == "disco":
            return within_disco(ring)
        if ring in memo:
            return memo[ring]
        for sgg in geo.sggs_within(g["lat"], g["lng"], ring):
            if sgg not in rows_by_sgg:
                try:
                    rows_by_sgg[sgg] = molit.window_rows(sgg, cat, cutoff)
                except molit.MolitError as e:
                    rows_by_sgg[sgg] = []
                    notes.append(str(e))
                    notes.append("MOLIT_FAIL")
        cand = [r for rs in rows_by_sgg.values() for r in rs
                if room_class(r["ex"]) == rc and area * 0.8 <= r["ex"] <= area * 1.2 and r["jb"]
                and not (r["jb"] == jb and r["region"].endswith(g["dong"]))]
        pos = geo.geocode_lots([r["region"] + " " + r["jb"] for r in cand])
        out = []
        for r in cand:
            p = pos.get(r["region"] + " " + r["jb"])
            if p:
                d = geo.hav(g["lat"], g["lng"], p[0], p[1])
                if d <= ring:
                    out.append(dict(r, dist=round(d)))
        memo[ring] = out
        return out

    stages = [(min(r, radius), tol) for r, tol in STAGES if build_yr or tol is None]
    stages = list(dict.fromkeys(stages))

    def pick(ring, tol):
        c = _collapse_bundles(within(ring))
        if tol is not None:
            c = [r for r in c if r["yr"] and abs(r["yr"] - build_yr) <= tol]
        return _prefer_brokered(c, need=3)

    # 연식을 맞춘 단계에서 5건(없으면 3건)을 먼저 찾고, 그래도 없을 때만 연식 무관으로 푼다
    aged = [s for s in stages if s[1] is not None]
    for need in (5, 3):
        for ring, tol in aged:
            c = pick(ring, tol)
            if len(c) >= need:
                return ring, tol, c
    c = pick(stages[-1][0], None)
    return stages[-1][0], None, c


def estimate(address, area=None, kind=None, radius=2000, years=2, ho=None, dong=None):
    res = {"input": address, "notes": [], "price": None, "method": "가격정보 없음", "conf": "-"}
    try:
        return _estimate(res, address, area, kind, radius, years, ho, dong)
    finally:      # 국토부를 못 받은 결과는 잠정치 — 배치가 다음 날 다시 돈다
        res["molit_fail"] = "MOLIT_FAIL" in res["notes"]
        res["notes"] = list(dict.fromkeys(n for n in res["notes"] if n != "MOLIT_FAIL"))


def _estimate(res, address, area, kind, radius, years, ho, dong):
    notes = res["notes"]
    p = geo.parse_address(address)
    g = geo.geocode(p["query"])
    if not g:
        res["error"] = "지번 주소를 찾지 못함: %s" % p["query"]
        return res
    res.update(addr=g["addr"], pnu=g["pnu"])
    cutoff = _cutoff(years)
    lot = short = None
    raw = []
    try:
        lot = disco.lot(g["pnu"])
        short = disco.short(g["pnu"])
        if lot and lot.get("uuid"):
            raw = disco.sales(lot["uuid"])
    except Exception as e:
        notes.append("디스코 조회 실패: %s" % str(e)[:80])
    short = short or {}
    res["name"] = short.get("name") or ""
    build_yr = int(str(short.get("const_year") or "0")[:4] or 0) or None
    res["build_year"] = build_yr

    # 전용면적: 인자 > 호수로 전유부 조회
    ho, dong = ho or p["ho"], dong or p["dong"]
    use = ""
    if ho and (area is None or kind is None):
        try:
            u = disco.unit_area(g["pnu"], ho, dong, p["floor"])
        except Exception as e:
            u = None
            notes.append("전유부 조회 실패: %s" % str(e)[:80])
        if u and u.get("ambiguous"):
            notes.append("호수 %s 가 여러 동에 있음(동 지정 필요): %s" % (ho, ", ".join("%s %s㎡" % (h["dong"], h["area"]) for h in u["ambiguous"][:6])))
        elif u:
            use = u["use"]
            if area is None:
                area = u["area"]
                notes.append("전용면적은 전유부(%s %s)에서 조회" % (u["dong"], u["ho"]))
        elif area is None:
            notes.append("호수 %s 의 전유부를 찾지 못함" % ho)

    # 유형: 인자 > 전유부 용도 > 디스코 요약
    if kind:
        typ = KIND[kind]
    elif "오피스텔" in use:
        typ = 4
    elif "아파트" in use:
        typ = 3
    elif re.search(r"다세대|연립|도시형", use):
        typ = 2
    elif short.get("type") in TYPE_NM:
        typ = short["type"]
    else:
        # 주상복합 등(디스코 type 6): 이 필지 거래의 유형 다수결. 면적을 알면 그 면적 거래로 좁힌다
        ts = [t["type"] for t in raw if t["type"] in TYPE_NM and (area is None or abs(t["ex"] - area) <= 1.0)] \
            or [t["type"] for t in raw if t["type"] in TYPE_NM]
        if ts:
            typ = Counter(ts).most_common(1)[0][0]
            notes.append("복합건물 — 거래 이력 다수결로 %s 판정(--kind 로 지정 가능)" % TYPE_NM[typ])
        else:
            typ = 2
            notes.append("유형을 판별 못 해 연립다세대로 가정(--kind 로 지정 가능)")
    res.update(type=TYPE_NM[typ], area=area, room=room_class(area) if area else None)

    same = _same_building(g, raw, short, typ, cutoff, notes)
    res["same_trades"] = same
    if area is None:
        groups = {}
        for t in same:
            groups.setdefault(round(t["ex"], 1), []).append(t)
        res["by_area"] = [{"ex": k, "room": room_class(k), "n": len(v), "latest": v[0]["ymd"], "amt": v[0]["amt"]} for k, v in sorted(groups.items())]
        res["method"] = "면적 미지정"
        notes.append("전용면적(또는 호수)을 주면 환산·주변 대체까지 계산")
        return res

    def fill(method, conf, ts, price, **kw):
        amts = [t["amt"] for t in ts]
        res.update(price=int(round(price)), method=method, conf=conf, n=len(ts), latest=max(t["ymd"] for t in ts),
                   lo=min(amts), hi=max(amts), used=ts, **kw)

    # ① 동일건물·동일면적(±1㎡): 최근 1건(중개거래 우선)
    exact = [t for t in same if abs(t["ex"] - area) <= 1.0]
    if exact:
        use_ = _prefer_brokered(exact)
        top = max(use_, key=lambda t: t["ymd"])
        fill("동일건물·동일면적", "상", exact, top["amt"], median=int(statistics.median(t["amt"] for t in exact)))
        if top.get("deal") == "직거래":
            notes.append("최근 거래가 직거래(특수관계 가능)")
        if abs(top["ex"] - area) > 0.05:
            notes.append("면적차 %+.1f㎡" % (top["ex"] - area))
        return res

    # ② 동일건물·면적환산: 가장 가까운 면적대의 ㎡단가 중앙값 × 대상 면적
    conv = None
    if same:
        dmin = min(abs(t["ex"] - area) for t in same)
        grp = _prefer_brokered([t for t in same if abs(t["ex"] - area) <= dmin + 1.0])[:3]   # 최근 3건(same 은 최신순)
        ref_ex = statistics.median(t["ex"] for t in grp)
        unit = statistics.median(t["amt"] / t["ex"] for t in grp)
        ratio = ref_ex / area
        ok = 0.8 <= ratio <= 1.25 and room_class(ref_ex) == room_class(area)
        conv = (grp, unit * area, ok, "[면적환산] %.2f㎡ 최근 %d건 ㎡당 %.0f만 → %.2f㎡" % (ref_ex, len(grp), unit, area))
        if ok:
            fill("동일건물·면적환산", "중", grp, conv[1])
            notes.append(conv[3])
            return res

    # ③ 주변 대체: 동일 유형·같은 룸 구분·전용 ±20%·연식 근접
    ring, tol, comps = _nearby(g, typ, area, build_yr, cutoff, radius, notes)
    if comps:
        units = [c["amt"] / c["ex"] for c in comps]
        conf = "중" if len(comps) >= 5 and ring <= 1000 and tol == 5 else "하"
        res.update(price=int(round(statistics.median(units) * area)), method="주변%s %dm·%s" % ("(디스코)" if SOURCE == "disco" else "", ring, "연식±%d년" % tol if tol else "연식 무관"),
                   conf=conf, n=len(comps), latest=max(c["ymd"] for c in comps),
                   lo=int(round(_pct(units, .25) * area)), hi=int(round(_pct(units, .75) * area)),
                   comps=sorted(comps, key=lambda c: c["dist"])[:15])
        if any(c.get("deal") == "직거래" for c in comps):
            notes.append("중개거래가 3건 미만이라 직거래 포함")
        if conv:
            notes.append("참고(면적 차이 커서 미채택) " + conv[3] + " = %d만" % conv[1])
        if typ == 3:
            notes.append("아파트는 단지 간 격차가 커서 주변 대체값은 참고용")
        return res
    if conv:
        fill("동일건물·면적환산(면적차 큼)", "하", conv[0], conv[1])
        notes.append(conv[3])
    return res
