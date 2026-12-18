"""국토부 실거래 '자료제공' CSV(시군구×유형×연도 1요청). 연 단위로 캐시한다.

⚠️ 일일 다운로드 100건 한도. 에러는 빈 결과로 삼키지 않고 MolitError 로 올린다.
"""
import csv, datetime, io, os, time
from . import net

BASE = "https://rt.molit.go.kr"
CAT = {2: "B", 3: "A", 4: "D"}          # 디스코 type → 국토부 유형(연립다세대·아파트·오피스텔)
_DIR = os.path.join(net.CACHE, "molit")
_sess = None


class MolitError(RuntimeError):
    pass


def _s():
    global _sess
    if _sess is None:
        _sess = net.session()
        _sess.get(BASE + "/pt/xls/xls.do", timeout=30)
    return _sess


def _num(s):
    try:
        return float((s or "").replace(",", "").strip())
    except ValueError:
        return None


OPEN_TTL = 1          # 진행 중 구간(오늘까지) 캐시 유효일. 여러 날 걸리는 배치는 늘려 쓴다
_blocked = None       # 일일 한도 등에 걸리면 그 메시지. 이후 요청은 즉시 실패시킨다


def _fresh(meta, to, closed):
    if not meta:
        return False
    got = datetime.date.fromisoformat(meta["downloaded_at"])
    if closed and got >= to + datetime.timedelta(days=30):
        return True                      # 닫힌 구간 + 신고기한 지난 뒤 받은 것 → 확정
    return (net.today() - got).days < (max(7, OPEN_TTL) if closed else OPEN_TTL)


def chunk_rows(sgg, cat, fr, to):
    """한 시군구·유형의 [fr, to] 구간(최대 1년) 매매 행(정규화). 캐시 히트면 요청 없음."""
    global _blocked
    closed = to < net.today()
    path = os.path.join(_DIR, "%s_%s_%s.json" % (sgg, cat, fr.strftime("%Y%m")))
    j = net.load(path)
    if j and _fresh(j, to, closed):
        return j["rows"]
    if _blocked:
        if j:
            return j["rows"]
        raise MolitError(_blocked)
    d = {"srhThingNo": cat, "srhDelngSecd": "1", "srhAddrGbn": "1", "srhLfstsSecd": "1", "sidoNm": "", "sggNm": "", "emdNm": "전체",
         "loadNm": "", "areaNm": "전체", "hsmpNm": "", "srhSidoCd": sgg[:2], "srhSggCd": sgg, "srhEmdCd": "", "srhLoadCd": "", "srhHsmpCd": "",
         "srhArea": "", "srhLrArea": "", "srhRoadNm": "", "srhFromAmount": "", "srhToAmount": "", "mobileAt": "",
         "srhFromDt": fr.isoformat(), "srhToDt": min(to, net.today()).isoformat()}
    year = fr.strftime("%Y-%m")
    try:
        time.sleep(2)
        chk = _s().post(BASE + "/pt/xls/ptXlsDownDataCheck.do", data=d, timeout=40).json()
    except Exception as e:
        if j:
            return j["rows"]             # 네트워크 실패 시 묵은 캐시라도 쓴다
        raise MolitError("국토부 조회 실패 %s %s %s: %s" % (sgg, cat, year, str(e)[:100]))
    if chk.get("error"):
        _blocked = "국토부 차단/한도: %s" % chk["error"]
        if j:
            return j["rows"]
        raise MolitError(_blocked)
    rows = []
    if int(chk.get("cnt") or 0) > 0:
        time.sleep(2)
        r = _s().post(BASE + "/pt/xls/ptXlsCSVDown.do", data=d, timeout=90)
        text = r.content.decode("cp949", "replace")
        lines = text.splitlines()
        start = next((i for i, l in enumerate(lines[:40]) if l.startswith('"NO"') or l.startswith("NO,")), None)
        if start is None:
            msg = "국토부 CSV 헤더 없음 %s %s %s: %s" % (sgg, cat, year, text[:120].replace("\n", " "))
            if "error" in text[:200] or "횟수" in text[:200]:
                _blocked = "국토부 차단/한도: " + text[:120].replace("\n", " ")
            raise MolitError(msg)
        for t_ in csv.DictReader(io.StringIO("\n".join(lines[start:]))):
            ex, amt = _num(t_.get("전용면적(㎡)")), _num(t_.get("거래금액(만원)"))
            if not ex or not amt or not t_.get("계약년월"):
                continue
            region = (t_.get("시군구") or "").strip()
            rows.append({"region": region, "jb": (t_.get("번지") or "").strip(), "name": t_.get("건물명") or t_.get("단지명") or "",
                         "ex": ex, "plot": _num(t_.get("대지권면적(㎡)")), "ymd": t_["계약년월"] + "%02d" % int(t_.get("계약일") or 1),
                         "amt": int(amt), "floor": (t_.get("층") or "").strip(), "yr": int(_num(t_.get("건축년도")) or 0),
                         "deal": t_.get("거래유형") or "", "cancel": (t_.get("해제사유발생일") or "-").strip() not in ("-", "")})
    net.save(path, {"downloaded_at": net.today().isoformat(), "cnt": chk.get("cnt"), "rows": rows})
    return rows


def window_rows(sgg, cat, cutoff_ymd):
    """cutoff(YYYYMMDD) 이후 계약분, 해제 제외. 구간은 cutoff 가 속한 달 1일부터 1년 단위 → 2년 창이면 2~3요청."""
    t = net.today()
    fr = datetime.date(int(cutoff_ymd[:4]), int(cutoff_ymd[4:6]), 1)
    out = []
    while fr <= t:
        nxt = datetime.date(fr.year + 1, fr.month, 1)
        out += [r for r in chunk_rows(sgg, cat, fr, nxt - datetime.timedelta(days=1)) if r["ymd"] >= cutoff_ymd and not r["cancel"]]
        fr = nxt
    return out
