"""디스코(disco.re) 무로그인: 필지 uuid, 건물 요약(준공·유형), 매매 실거래 전건, 호수→전용면적."""
import re, time
from . import net

_H = {"X-Requested-With": "XMLHttpRequest", "Referer": "https://disco.re/", "Origin": "https://disco.re"}
_sess = None


def _s():
    global _sess
    if _sess is None:
        _sess = net.session()
        _sess.get("https://disco.re/", timeout=30)      # 워밍 필수
    return _sess


def _get(path, host="https://disco.re", **params):
    time.sleep(0.2)
    return net.get_json(_s(), host + path, params=params, headers=_H)


def lot(pnu):
    return _get("/home/get_latlng_data_by_pnu/", pnu=pnu)


def short(pnu):
    return _get("/common/short_info/", p=pnu)


def sales(uuid):
    """매매 실거래 전건. [{ymd, ex, floor, amt, plot, type, cancel}] (만원, ㎡)"""
    j = _get("/common/real_price_table/", uuid=uuid, area="0", default_area="0", around="1000", offset="0", type="1", year="0")
    out = []
    for t in j.get("real_price") or []:
        if not t.get("price") or not t.get("exclusive_area"):
            continue
        out.append({"ymd": str(t["d"]), "ex": float(t["exclusive_area"]), "floor": str(t.get("floor") or ""), "amt": int(t["price"]),
                    "plot": t.get("land_area"), "type": t.get("type"), "cancel": bool(t.get("cancel")), "src": "disco"})
    return out


def _digits(s):
    return re.sub(r"\D", "", s or "")


def unit_area(pnu, ho, dong=None, floor=None):
    """집합건물 전유부에서 호수의 전용면적(㎡)을 찾는다. 못 찾으면 None.
    반환: {area, use, dong, ho} — 동이 여럿인데 동을 안 주면 같은 호수가 하나뿐일 때만 확정."""
    D = "https://data.disco.re"
    hd = _digits(ho)
    if not hd:
        return None
    base = str(ho).upper().startswith(("B", "지"))
    if floor is None:
        if len(hd) < 3:
            return None
        fl = str(int(hd[:-2]))
    else:
        fl = str(abs(int(floor)))
        base = base or str(floor).startswith("-")
    g = "지하" if base else "지상"
    dj = _get("/home/arch_ziphap_info_dong_2/", host=D, p=pnu)
    dongs = [d or "" for d in (dj.get("jeonyu") or [""])]
    if dong:
        m = [d for d in dongs if _digits(d) == _digits(dong) or d.replace("동", "") == str(dong).replace("동", "")]
        dongs = m or dongs
    hits = []
    for jd in dongs[:12]:
        hj = _get("/home/arch_ziphap_info_ho_2/", host=D, p=pnu, jd=jd, dd=(dj.get("daeji") or ["0000"])[0] or "0000", g=g, jf=fl, df=fl)
        for h in hj.get("jeonyu") or []:
            lab = str(h[1])
            if re.fullmatch(r"\d+-\d+호?", lab):   # 호 라벨이 '102-2001'(동-호)인 주상복합
                a, b = lab.rsplit("-", 1)
                if _digits(b) != hd or (dong and _digits(a) and _digits(a) != _digits(dong)):
                    continue
            elif _digits(lab) != hd:
                continue
            x = _get("/home/arch_exclusive_share_list/", host=D, p=pnu, d=jd, t=g, f=fl, h=h[0])
            je = [q for q in x.get("parts", []) if q.get("e28") == "전유" and q.get("e38")]
            if je:
                hits.append({"area": round(sum(float(q["e38"]) for q in je), 2), "use": "/".join(sorted({q.get("e37") or "" for q in je})), "dong": jd, "ho": h[1]})
    if not hits:
        return None
    if len({h["area"] for h in hits}) > 1:
        return {"ambiguous": hits}
    return hits[0]
