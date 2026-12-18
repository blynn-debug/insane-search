"""'주거용_주소_면적_근저당순위_금액.xlsx' 류 엑셀의 '근저당 상세' 시트에 전용면적·실거래가 추정 열을 붙인다.

  py -3.14 -X utf8 -m resi_price.batch_xlsx "C:\\...\\주거용_주소_면적_근저당순위_금액.xlsx" [--sido 서울 경기] [--write-only]

- 물건 목록·유형·면적은 '주거용' 시트에서 읽는다(키 = 사건번호 + 주소).
- 국토부 일일 한도(100건)에 걸리면 멈춘다. 다음 날 같은 명령을 다시 돌리면 남은 물건만 이어서 한다.
- 결과는 원본 옆 '<이름>_실거래가추정.xlsx' 로 저장한다(원본은 건드리지 않음).
"""
import argparse, glob, os, re, sys, time
from collections import Counter
import openpyxl
from openpyxl.styles import Alignment, PatternFill
from copy import copy
from . import net, molit, geo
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
        if geo.sido_of(r[1]) not in sidos:
            it["skip"] = "대상 외(%s만 산정)" % "·".join(sidos)
        elif kind is None:
            it["skip"] = "미지원 유형(%s)" % (r[2] or "").split("/")[-1].strip()
        elif re.search(r"외\s*\d+\s*개?\s*호", r[1]) or (area and area > (330 if kind == "아파트" else 200)):
            it["skip"] = "복수 호실 일괄(면적 %s㎡) — 미산정" % area
        items[key] = it
    return items


def merged_state(main, disco):
    """국토부 경로 확정값 > 디스코 경로 값 > 국토부 경로 잠정값."""
    out = dict(main)
    for k, v in disco.items():
        if not (main.get(k) or {}).get("final"):
            out[k] = v
    return out


def run(items, state, state_path, other_path=None, reverse=False, shard=(0, 1)):
    other = net.load(other_path, {}) if other_path else {}
    # 조각마다 기준 목록이 같아야 경계가 안 어긋난다 → 자기 것뿐 아니라 모든 조각·국토부 경로의 완료분을 뺀다
    done = set(k for k, v in other.items() if v.get("final"))
    for f in glob.glob(re.sub(r"(_disco\d+)?\.json$", "", state_path) + "*.json"):
        if not f.endswith("_tank.json"):
            done |= set(k for k, v in net.load(f, {}).items() if v.get("final"))
    todo = [k for k, it in items.items() if not it["skip"] and k not in done]
    pairs = Counter((sgg_key(items[k]["addr"]), items[k]["kind"]) for k in todo)
    todo.sort(key=lambda k: (-pairs[(sgg_key(items[k]["addr"]), items[k]["kind"])], sgg_key(items[k]["addr"]), items[k]["kind"]))
    if reverse:
        todo.reverse()                      # 병렬 실행: 국토부 경로가 앞에서, 디스코 경로가 뒤에서부터 처리
    todo = todo[shard[0]::shard[1]]
    print("남은 물건 %d건 / 시군구·유형 조합 %d개" % (len(todo), len(pairs)), flush=True)
    t0 = time.time()
    for n, k in enumerate(todo):
        it = items[k]
        if other_path and n % 20 == 0:
            other = net.load(other_path, {})
        if (other.get(k) or {}).get("final"):
            continue                        # 다른 경로가 이미 확정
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


# 최종 시트에 남기는 열(원본 10열 중 '등기 구분'·'분류' 제외, 추가 열 중 방식·신뢰·근거건수·비고·낙찰 근거·사례수 제외)
DROP_ORIG = {"등기 구분", "분류"}
DROP_NEW = {"추정 방식", "신뢰", "근거건수", "추정 비고", "낙찰 근거(3년)", "낙찰 사례수"}
FINAL_WIDTH = {"사건번호·관리번호": 16.25, "주소": 53.5, "표시 순서": 7.9, "등기순번": 14, "근저당권자": 22, "채권최고액 (원)": 13.25, "접수일": 10.9, "권리종류": 13.6,
               "주거유형": 14, "감정가(원)": 15, "전용면적(㎡)": 11, "룸구분": 8, "실거래가 추정(원)": 16, "최근거래일": 12,
               "낙찰가율 중앙값(%)": 12, "낙찰가율 범위(%)": 14, "낙찰가 환산(원)": 16, "최근 낙찰일": 12, "동일 지번 낙찰 내역": 40,
               "앞선 근저당 합계(원)": 16, "대상 포함 합계(원)": 16}      # 모범양식(서울경기_주거용_최종자체수정.xlsx) 너비
# 근저당권자 이름에 이 말이 들어가면 그 행은 뺀다(금융·공공·대부·유동화 계열)
EXCLUDE_CREDITOR = ["대부", "새마을금고", "농협", "수협", "신협", "은행", "한국자산관리공사", "스탠다드", "캐피탈", "신탁",
                    "소상공인자영업자새출발기금", "파이낸셜", "산림조합", "리드코프", "보험", "축협", "유동화", "한국주택금융공사", "신용보증", "상호신용금고", "재단법인", "주택도시보증공사", "사랑모아금융서비스", "상상인플러스", "케이뱅크", "투자증권", "공단", "세무서"]


def write(src, items, state, sheet="근저당 상세", suffix="_실거래가추정", all_cols=False, all_creditors=False, case="분리"):
    """case: '분리'(기본) = 한 파일에 경매 시트와 공매 시트를 따로 / '경매'·'공매' = 그것만 / '전체' = 한 시트에 이어서."""
    wb = openpyxl.load_workbook(src)
    ws = wb[sheet]
    tank = net.load(os.path.join(net.CACHE, "batch", os.path.splitext(os.path.basename(src))[0] + "_tank.json"), {})
    sums = {}                                  # '대상별 합계' 시트: (사건, 주소, 등기구분, 근저당권자, 등기순번) → (앞선 합계, 대상 포함 합계)
    for r in list(wb["대상별 합계"].iter_rows(values_only=True))[1:]:
        sums[(r[0], r[1], r[2], r[3], r[4])] = (r[7], r[8])
    if case == "분리":
        ws2 = wb.copy_worksheet(ws)             # 가공 전 원본을 복사해 공매 시트로 쓴다
        for w, cs in ((ws, "경매"), (ws2, "공매")):
            _fill(w, items, state, tank, sums, all_cols, all_creditors, cs)
            w.title = "%s(%s)" % (sheet, cs)
    else:
        _fill(ws, items, state, tank, sums, all_cols, all_creditors, case)
    out = os.path.splitext(src)[0] + suffix + ".xlsx"
    wb.save(out)
    return out


def _fill(ws, items, state, tank, sums, all_cols, all_creditors, case):
    nrow0 = ws.max_row
    c0 = ws.max_column + 1
    hdr = ws.cell(1, 2)
    for i, h in enumerate(HEAD):
        c = ws.cell(1, c0 + i, h)
        c.font, c.fill, c.border, c.alignment = copy(hdr.font), copy(hdr.fill), copy(hdr.border), copy(hdr.alignment)
    txt_style, num_style = copy(ws.cell(2, 2)._style), copy(ws.cell(2, 8)._style)      # 본문 서식은 원본 열 것을 그대로 쓴다

    # 사건번호 → 물건번호 순으로 재정렬(경매: 연도·번호·(물건번호), 공매: 관리번호의 숫자 마디 순). 같은 물건 안의 원래 순서는 유지한다
    def case_key(v):
        v = str(v or "")
        m = re.match(r"\s*(\d{4})타경(\d+)(?:\((\d+)\))?", v)
        if m:
            return (0, int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), ())
        return (1, 0, 0, 0, tuple(int(x) for x in re.findall(r"\d+", v)))

    data = [[ws.cell(r, c).value for c in range(1, c0)] for r in range(2, nrow0 + 1)]
    n_all = len(data)
    if not all_creditors:
        data = [d for d in data if not any(w in re.sub(r"\s", "", str(d[5] or "")) for w in EXCLUDE_CREDITOR)]
    if case != "전체":                          # 경매(…타경…) / 공매(관리번호) 분리
        data = [d for d in data if str(d[0] or "").startswith("공매") == (case == "공매")]
    print("근저당 상세 %d행 → 제외 키워드·%s 적용 후 %d행" % (n_all, case, len(data)))
    print("남은 근저당권자 분류:", Counter(d[6] for d in data).most_common())
    first = {}
    for i, d in enumerate(data):
        first.setdefault((d[0], d[1]), i)
    order = sorted(range(len(data)), key=lambda i: (case_key(data[i][0]), first[(data[i][0], data[i][1])], i))
    if len(data) < n_all:
        ws.delete_rows(len(data) + 2, n_all - len(data))
    dist = Counter()
    bands = [PatternFill("solid", fgColor="FFF2CC"), PatternFill("solid", fgColor="E2EFDA")]   # 사건번호별 교대 색(연노랑·연녹색)
    band, prev = 1, None
    ncol = c0 + len(HEAD) - 1
    center = Alignment(vertical="center", wrap_text=False)
    right = Alignment(vertical="center", horizontal="right", wrap_text=False)
    for row, i in enumerate(order, start=2):
        d = data[i]
        for c, v in enumerate(d, start=1):
            ws.cell(row, c).value = v.replace("\n", " ") if isinstance(v, str) else v      # 줄바꿈이 행 높이를 키운다
        key = "%s|%s" % (d[0], d[1])
        if d[0] != prev:                       # 사건번호가 바뀔 때마다 색 교대
            band, prev = 1 - band, d[0]
        it = items.get(key)
        vals = [None] * len(HEAD)
        if not it:
            dist["주거용 시트에 없음"] += 1
        else:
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
            sm = sums.get((d[0], d[1], d[2], d[5], d[4])) or (None, None)
            tk = [None] * 7
            if t.get("n"):
                tk = ["%s%s" % (t["basis"], "" if t["basis"] == "동일 지번" else " 1km"), t["n"], t["rate"], "%s~%s" % (t["rate_lo"], t["rate_hi"]),
                      t.get("amt"), t["latest"], " / ".join(t.get("same") or []) or None]
            elif key in tank:
                tk[0] = t.get("basis") or "1km 내 낙찰 사례 없음"
            vals = [it["typ"], it["apsl"], area, room_class(area) if area else None, s["price"] * 10000 if s.get("price") else None, method,
                    s.get("conf") if s.get("price") else None, s.get("n") if s.get("price") else None,
                    ("%s-%s-%s" % (s["latest"][:4], s["latest"][4:6], s["latest"][6:])) if s.get("latest") and s.get("price") else None,
                    " / ".join(notes) or None] + tk + list(sm)
            dist[re.sub(r"\d+m.*| \(잠정\)|\(.*\)$|\(면적.*", "", method).strip()] += 1
        for j, v in enumerate(vals):
            c = ws.cell(row, c0 + j, v)
            num = isinstance(v, (int, float))
            c._style = copy(num_style if num else txt_style)
            if j in MONEY and num:
                c.number_format = "#,##0"
            elif num:
                c.number_format = "General"
        for cc in range(1, ncol + 1):
            c = ws.cell(row, cc)
            c.fill = bands[band]
            c.alignment = right if isinstance(c.value, (int, float)) else center
        ws.row_dimensions[row].height = 18
    # 열 정리: 필요 없는 열 삭제(오른쪽부터) → 너비·필터 범위 재설정
    if not all_cols:
        heads = [ws.cell(1, c).value for c in range(1, ncol + 1)]
        for c in range(ncol, 0, -1):
            if heads[c - 1] in DROP_ORIG or (c >= c0 and heads[c - 1] in DROP_NEW):
                ws.delete_cols(c)
    from openpyxl.utils import get_column_letter
    last = ws.max_column
    for c in range(1, last + 1):
        ws.column_dimensions[get_column_letter(c)].width = FINAL_WIDTH.get(ws.cell(1, c).value, 14)
        ws.column_dimensions[get_column_letter(c)].hidden = False
    for c in range(last + 1, ncol + 2):         # 지운 자리의 옛 너비 정보 제거
        ws.column_dimensions.pop(get_column_letter(c), None)
    ws.auto_filter.ref = "A1:%s%d" % (get_column_letter(last), len(data) + 1)
    ws.freeze_panes = "A2"                     # 원본에 저장된 커서 위치(수천 행 아래)를 맨 위로 되돌린다
    if ws.sheet_view.pane:
        ws.sheet_view.pane.topLeftCell = "A2"
    for sel in ws.sheet_view.selection:
        sel.activeCell, sel.sqref = "A2", "A2"
    print("방식 분포(%s, 근저당 상세 행 기준):" % case)
    for k, v in dist.most_common():
        print("  %6d  %s" % (v, k))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xlsx")
    ap.add_argument("--sido", nargs="+", default=["서울", "경기"])
    ap.add_argument("--write-only", action="store_true")
    ap.add_argument("--all-cols", action="store_true", help="방식·신뢰·비고 등 숨긴 열까지 모두 남긴다")
    ap.add_argument("--all-creditors", action="store_true", help="금융·공공·대부 근저당권자 행도 남긴다")
    ap.add_argument("--case", choices=["분리", "전체", "경매", "공매"], default="분리", help="분리 = 한 파일에 경매·공매 시트 따로(기본) / 전체 = 한 시트 / 경매·공매 = 그것만")
    ap.add_argument("--suffix", default="_실거래가추정", help="결과 파일명 접미사")
    ap.add_argument("--shard", default="0/1", help="i/n — 남은 물건을 n등분해 i번째만(프로세스 여러 개로 나눠 돌릴 때)")
    ap.add_argument("--source", choices=["molit", "disco"], default="molit", help="disco = 국토부 없이 디스코만(일일 한도 회피)")
    a = ap.parse_args()
    sys.modules["resi_price.estimate"].SOURCE = a.source      # 패키지 속성 estimate 는 함수라 모듈은 sys.modules 로 잡는다
    molit.OPEN_TTL = 14                    # 여러 날에 걸쳐 도는 배치: 진행 중 구간을 매일 다시 받지 않는다
    stem = os.path.join(net.CACHE, "batch", os.path.splitext(os.path.basename(a.xlsx))[0])
    si, sn = (int(x) for x in a.shard.split("/"))
    main_path, disco_path = stem + ".json", stem + "_disco%d.json" % si
    state_path, other_path = (disco_path, main_path) if a.source == "disco" else (main_path, disco_path)
    state = net.load(state_path, {})
    if a.sido == ["전국"]:
        a.sido = geo.SIDOS
    items = load_items(openpyxl.load_workbook(a.xlsx, read_only=True), a.sido)
    print("물건 %d건 | 산정 대상 %d건 | 완료 %d건" % (len(items), sum(1 for i in items.values() if not i["skip"]),
                                            sum(1 for k, i in items.items() if not i["skip"] and (state.get(k) or {}).get("final"))))
    print("제외 사유:", Counter(re.sub(r"\(.*", "", i["skip"]) for i in items.values() if i["skip"]).most_common())
    if a.shard != "0/1" and not a.write_only:
        run(items, state, state_path, other_path, reverse=a.source == "disco", shard=(si, sn))
        return                              # 조각 실행은 엑셀을 쓰지 않는다(마지막에 --write-only)
    if not a.write_only:
        run(items, state, state_path, other_path, reverse=a.source == "disco", shard=(si, sn))
    dz = {}
    for f in glob.glob(stem + "_disco*.json"):
        dz.update(net.load(f, {}))
    state = merged_state(net.load(main_path, {}), dz)
    print("저장:", write(a.xlsx, items, state, suffix=a.suffix, all_cols=a.all_cols, all_creditors=a.all_creditors, case=a.case))
    left = sum(1 for k, i in items.items() if not i["skip"] and not (state.get(k) or {}).get("final"))
    print("남은 물건 %d건" % left)


if __name__ == "__main__":
    main()
