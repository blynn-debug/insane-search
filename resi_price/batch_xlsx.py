"""'주거용_주소_면적_근저당순위_금액.xlsx' 류 엑셀의 '근저당 상세' 시트에 전용면적·실거래가 추정 열을 붙인다.

  py -3.14 -X utf8 -m resi_price.batch_xlsx "C:\\...\\주거용_주소_면적_근저당순위_금액.xlsx" [--sido 서울 경기] [--write-only]

- 물건 목록·유형·면적은 '주거용' 시트에서 읽는다(키 = 사건번호 + 주소).
- 국토부 일일 한도(100건)에 걸리면 멈춘다. 다음 날 같은 명령을 다시 돌리면 남은 물건만 이어서 한다.
- 결과는 원본 옆 '<이름>_실거래가추정.xlsx' 로 저장한다(원본은 건드리지 않음).
"""
import argparse, os, re, sys, time
from collections import Counter
import openpyxl
from openpyxl.styles import Alignment
from copy import copy
from . import net, molit
from .estimate import estimate, room_class

sys.stdout.reconfigure(encoding="utf-8")
HEAD = ["주거유형", "감정가(원)", "전용면적(㎡)", "룸구분", "실거래가 추정(원)", "추정 방식", "신뢰", "근거건수", "최근거래일", "추정 비고",
        "낙찰 근거(3년)", "낙찰 사례수", "낙찰가율 중앙값(%)", "낙찰가율 범위(%)", "낙찰가 환산(원)", "최근 낙찰일", "동일 지번 낙찰 내역",
        "앞선 근저당 합계(원)", "대상 포함 합계(원)"]
WIDTH = [14, 15, 11, 8, 16, 24, 6, 9, 12, 40, 20, 10, 12, 14, 16, 12, 50, 16, 16]
MONEY = {1, 4, 14, 17, 18}


def kind_of(t):
    t = t or ""
    if "도시형" in t:
        return "auto"                     # 등기상 아파트·다세대가 섞여 있어 건물 정보로 판별
    if "아파트" in t:
        return "아파트"
    if "오피스텔" in t:
        return "오피스텔"
    if re.search(r"다세대|연립", t):
        return "빌라"
    return None


def area_of(txt):
    """'… / 건물면적: 59.905㎡(18.121평)' → (59.905, 지분여부). 지분이면 전체 면적."""
    m = re.search(r"건물면적:\s*(?:전체\s*)?([\d.]+)\s*㎡", txt or "")
    return (float(m.group(1)) if m else None), ("지분" in (txt or "").split("건물면적")[-1])


def sgg_key(a):
    k = a.split()
    return " ".join(k[:3] if len(k) > 2 and k[1].endswith("시") and k[2].endswith("구") else k[:2])


def load_items(wb, sidos):
    items = {}
    for r in list(wb["주거용"].iter_rows(values_only=True))[1:]:
        if not r[0] or not r[1]:
            continue
        key = "%s|%s" % (r[0], r[1])
        area, share = area_of(r[3])
        kind = kind_of(r[2])
        it = {"addr": r[1], "typ": r[2], "area": area, "share": share, "kind": kind, "skip": None, "apsl": r[4]}
        if r[1].split()[0][:2] not in sidos:
            it["skip"] = "대상 외(%s만 산정)" % "·".join(sidos)
        elif kind is None:
            it["skip"] = "미지원 유형(%s)" % (r[2] or "").split("/")[-1].strip()
        elif re.search(r"외\s*\d+\s*개?\s*호", r[1]) or (area and area > (330 if kind == "아파트" else 200)):
            it["skip"] = "복수 호실 일괄(면적 %s㎡) — 미산정" % area
        items[key] = it
    return items


def run(items, state, state_path):
    todo = [k for k, it in items.items() if not it["skip"] and not (state.get(k) or {}).get("final")]
    pairs = Counter((sgg_key(items[k]["addr"]), items[k]["kind"]) for k in todo)
    todo.sort(key=lambda k: (-pairs[(sgg_key(items[k]["addr"]), items[k]["kind"])], sgg_key(items[k]["addr"]), items[k]["kind"]))
    print("남은 물건 %d건 / 시군구·유형 조합 %d개" % (len(todo), len(pairs)), flush=True)
    t0 = time.time()
    for n, k in enumerate(todo):
        it = items[k]
        try:
            r = estimate(it["addr"], area=it["area"], kind=None if it["kind"] == "auto" else it["kind"])
        except Exception as e:
            r = {"error": "%s: %s" % (type(e).__name__, str(e)[:120]), "notes": [], "method": "오류", "molit_fail": True}
        if molit._blocked and r.get("molit_fail"):
            print("■ 중단: %s  (%d건 처리, 내일 같은 명령으로 이어서)" % (molit._blocked, n), flush=True)
            break
        keep = ("addr", "name", "type", "area", "room", "build_year", "price", "method", "conf", "n", "latest", "lo", "hi", "notes", "error")
        state[k] = {c: r.get(c) for c in keep}
        state[k]["final"] = not r.get("molit_fail") and not (r.get("error") or "").startswith(("RuntimeError", "Timeout", "Connection", "CurlError", "RequestsError"))
        if n % 20 == 0:
            net.save(state_path, state)
            print("%d/%d %.0f분 | %s | %s %s" % (n, len(todo), (time.time() - t0) / 60, it["addr"][:34], r.get("method"), r.get("price")), flush=True)
    net.save(state_path, state)


def write(src, items, state, sheet="근저당 상세"):
    wb = openpyxl.load_workbook(src)
    ws = wb[sheet]
    tank = net.load(os.path.join(net.CACHE, "batch", os.path.splitext(os.path.basename(src))[0] + "_tank.json"), {})
    sums = {}                                  # '대상별 합계' 시트: (사건, 주소, 등기구분, 근저당권자, 등기순번) → (앞선 합계, 대상 포함 합계)
    for r in list(wb["대상별 합계"].iter_rows(values_only=True))[1:]:
        sums[(r[0], r[1], r[2], r[3], r[4])] = (r[7], r[8])
    c0 = ws.max_column + 1
    hdr = ws.cell(1, 2)
    for i, h in enumerate(HEAD):
        c = ws.cell(1, c0 + i, h)
        c.font, c.fill, c.border, c.alignment = copy(hdr.font), copy(hdr.fill), copy(hdr.border), copy(hdr.alignment)
        ws.column_dimensions[c.column_letter].width = WIDTH[i]
    dist = Counter()
    for row in range(2, ws.max_row + 1):
        key = "%s|%s" % (ws.cell(row, 1).value, ws.cell(row, 2).value)
        it = items.get(key)
        if not it:
            dist["주거용 시트에 없음"] += 1
            continue
        s = state.get(key) or {}
        area = s.get("area") or it["area"]
        notes = list(s.get("notes") or [])
        if it["share"]:
            notes.insert(0, "지분 물건 — 전체 면적 기준 가격")
        if it["skip"]:
            method = it["skip"]
        elif not s:
            method = "대기(국토부 한도 — 다음 실행에서 산정)"
        elif s.get("error"):
            method, notes = "산정 실패", [s["error"]]
        else:
            method = s["method"] + ("" if s.get("final") else " (잠정)")
        t = (tank.get(key) or {}).get("stat") or {}
        sm = sums.get((ws.cell(row, 1).value, ws.cell(row, 2).value, ws.cell(row, 3).value, ws.cell(row, 6).value, ws.cell(row, 5).value)) or (None, None)
        tk = [None] * 7
        if t.get("n"):
            tk = ["%s%s" % (t["basis"], "" if t["basis"] == "동일 지번" else " 1km"), t["n"], t["rate"], "%s~%s" % (t["rate_lo"], t["rate_hi"]),
                  t.get("amt"), t["latest"], " / ".join(t.get("same") or []) or None]
        elif key in tank:
            tk[0] = t.get("basis") or "1km 내 낙찰 사례 없음"
        vals = [it["typ"], it["apsl"], area, room_class(area) if area else None, s["price"] * 10000 if s.get("price") else None, method, s.get("conf") if s.get("price") else None,
                s.get("n") if s.get("price") else None, ("%s-%s-%s" % (s["latest"][:4], s["latest"][4:6], s["latest"][6:])) if s.get("latest") and s.get("price") else None,
                " / ".join(notes) or None] + tk + list(sm)
        for i, v in enumerate(vals):
            c = ws.cell(row, c0 + i, v)
            if i in MONEY and v:
                c.number_format = "#,##0"
            if i in (9, 16):
                c.alignment = Alignment(wrap_text=False)
        dist[re.sub(r"\d+m.*| \(잠정\)|\(.*\)$|\(면적.*", "", method).strip()] += 1
    out = os.path.splitext(src)[0] + "_실거래가추정.xlsx"
    wb.save(out)
    print("\n방식 분포(근저당 상세 행 기준):")
    for k, v in dist.most_common():
        print("  %6d  %s" % (v, k))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xlsx")
    ap.add_argument("--sido", nargs="+", default=["서울", "경기"])
    ap.add_argument("--write-only", action="store_true")
    ap.add_argument("--source", choices=["molit", "disco"], default="molit", help="disco = 국토부 없이 디스코만(일일 한도 회피)")
    a = ap.parse_args()
    sys.modules["resi_price.estimate"].SOURCE = a.source      # 패키지 속성 estimate 는 함수라 모듈은 sys.modules 로 잡는다
    molit.OPEN_TTL = 14                    # 여러 날에 걸쳐 도는 배치: 진행 중 구간을 매일 다시 받지 않는다
    state_path = os.path.join(net.CACHE, "batch", os.path.splitext(os.path.basename(a.xlsx))[0] + ".json")
    state = net.load(state_path, {})
    items = load_items(openpyxl.load_workbook(a.xlsx, read_only=True), a.sido)
    print("물건 %d건 | 산정 대상 %d건 | 완료 %d건" % (len(items), sum(1 for i in items.values() if not i["skip"]),
                                            sum(1 for k, i in items.items() if not i["skip"] and (state.get(k) or {}).get("final"))))
    print("제외 사유:", Counter(re.sub(r"\(.*", "", i["skip"]) for i in items.values() if i["skip"]).most_common())
    if not a.write_only:
        run(items, state, state_path)
    print("저장:", write(a.xlsx, items, state))
    left = sum(1 for k, i in items.items() if not i["skip"] and not (state.get(k) or {}).get("final"))
    print("남은 물건 %d건" % left)


if __name__ == "__main__":
    main()
