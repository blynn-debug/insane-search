"""py -3.14 -m resi_price "서울 광진구 구의동 251-171 502호" [--area 29.4] [--kind 빌라] [--json]
   py -3.14 -m resi_price --file 목록.txt --out 결과.csv      (한 줄: 주소[<TAB>전용면적])"""
import argparse, csv, json, sys
from collections import Counter
from .estimate import estimate

sys.stdout.reconfigure(encoding="utf-8")


def _d(ymd):
    return "%s-%s-%s" % (ymd[:4], ymd[4:6], ymd[6:]) if ymd else ""


def show(r):
    if r.get("error"):
        print("✗", r["input"], "→", r["error"])
        return
    print("■ %s  %s" % (r["addr"], r.get("name") or ""))
    print("  유형 %s | 전용 %s㎡ (%s) | 준공 %s" % (r["type"], r["area"] if r["area"] else "?", r.get("room") or "-", r.get("build_year") or "?"))
    if r["price"]:
        print("  ▶ %s만원  [%s · 신뢰 %s · %d건 · 최근 %s · 범위 %s~%s만]" % (format(r["price"], ","), r["method"], r["conf"], r["n"], _d(r["latest"]), format(r["lo"], ","), format(r["hi"], ",")))
    else:
        print("  ▶ %s" % r["method"])
    for t in (r.get("used") or r.get("same_trades", []))[:8]:
        print("    동일건물 %s  %6.2f㎡ %3s층 %9s만  %s" % (_d(t["ymd"]), t["ex"], t["floor"], format(t["amt"], ","), t.get("deal") or t["src"]))
    for g in r.get("by_area", []):
        print("    전용 %.1f㎡(%s) %d건, 최근 %s %s만" % (g["ex"], g["room"], g["n"], _d(g["latest"]), format(g["amt"], ",")))
    for c in r.get("comps", []):
        print("    주변 %4dm %s %s %s  %6.2f㎡ %s년 %s  %9s만 (㎡당 %.0f) %s" % (c["dist"], c["region"].split()[-1], c["jb"], c["name"][:12], c["ex"], c["yr"] or "?", _d(c["ymd"]), format(c["amt"], ","), c["amt"] / c["ex"], c["deal"]))
    for n in r["notes"]:
        print("  ※", n)


def main():
    ap = argparse.ArgumentParser(prog="resi_price", description="지번 주소 → 최근 2년 주거용 매매 실거래가")
    ap.add_argument("address", nargs="?")
    ap.add_argument("--area", type=float, help="전용면적 ㎡ (없으면 주소의 호수로 전유부 조회)")
    ap.add_argument("--kind", choices=["빌라", "아파트", "오피스텔"])
    ap.add_argument("--ho")
    ap.add_argument("--dong")
    ap.add_argument("--radius", type=int, default=2000)
    ap.add_argument("--years", type=int, default=2)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--file")
    ap.add_argument("--out")
    a = ap.parse_args()
    kw = dict(kind=a.kind, radius=a.radius, years=a.years)
    if a.file:
        rows = []
        for line in open(a.file, encoding="utf-8-sig"):
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t")
            area = None
            if len(parts) > 1:
                try:
                    area = float(parts[1])
                except ValueError:
                    pass
            try:
                r = estimate(parts[0], area=area, **kw)
            except Exception as e:
                r = {"input": parts[0], "error": "%s: %s" % (type(e).__name__, str(e)[:150]), "notes": [], "method": "오류"}
            show(r)
            rows.append(r)
        print("\n방식 분포:", Counter(r.get("method", "오류").split("·연식")[0] for r in rows).most_common())
        print("신뢰 분포:", Counter(r.get("conf", "-") for r in rows).most_common())
        if a.out:
            cols = ["input", "addr", "name", "type", "area", "room", "build_year", "price", "method", "conf", "n", "latest", "lo", "hi"]
            with open(a.out, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["입력", "지번주소", "건물명", "유형", "전용㎡", "룸구분", "준공", "실거래가(만원)", "방식", "신뢰", "근거건수", "최근거래일", "하한", "상한", "비고"])
                for r in rows:
                    w.writerow([r.get(c, "") if r.get(c) is not None else "" for c in cols] + [" / ".join(r["notes"]) or r.get("error", "")])
            print("저장:", a.out)
        return
    if not a.address:
        ap.error("주소 또는 --file 이 필요합니다")
    r = estimate(a.address, area=a.area, ho=a.ho, dong=a.dong, **kw)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        show(r)


if __name__ == "__main__":
    main()
