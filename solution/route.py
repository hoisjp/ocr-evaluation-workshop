"""安いモデルで読めなかった答案だけを、上位モデルに回す（完成版）。

  python route.py --model gpt-6-luna --batch 10

同じフォルダーの run_compare.py を使う。
"""
import argparse
import csv
import sys

import run_compare as rc

UPPER = "gpt-6.2-sol"
OUT = rc.ROOT / "results" / "routing.csv"


def reason(sheet_id, first):
    """上位モデルに回す理由。回さないなら None。"""
    if sheet_id in first["problems"]:
        return first["problems"][sheet_id]
    text = first["texts"].get(sheet_id)
    if text is None:
        return "番号の抜け"  # リクエストが失敗し、答えが返らなかった
    if text == "":
        return "空の答え"
    return rc.UNREADABLE if text == rc.UNREADABLE else None


def main():
    p = argparse.ArgumentParser(description="答案の振り分け")
    p.add_argument("--model", required=True, help="最初に使うモデル")
    p.add_argument("--batch", type=int, default=10, choices=[1, 5, 10, 20, 40])
    p.add_argument("--limit", type=int)
    a = p.parse_args()
    resource, _, detail = rc.settings()
    client, sheets = rc.make_client(resource), rc.load_sheets(a.limit)

    # まとめ方の名前を分け、比較の結果と混ざらないようにする
    first = rc.run(client, a.model, sheets, a.batch, detail, method="振り分け（1回目）")
    if first["stopped"]:
        sys.exit("1回目で止まりました。エラーの内容を確認してください。")
    why = {s["id"]: r for s in sheets if (r := reason(s["id"], first))}
    second = {"texts": {}}
    if why:
        second = rc.run(client, UPPER, [s for s in sheets if s["id"] in why], 1, detail,
                        method="振り分け（2回目）")

    rows = []
    for s in sheets:
        i = s["id"]
        if i in why:
            text, by = second["texts"].get(i), UPPER
            if text in (None, "", rc.UNREADABLE):
                text, by = "", "人が確認"
        else:
            text, by = first["texts"][i], a.model
        rows.append({"答案": i, "1回目の答え": first["texts"].get(i) or "",
                     "回した理由": why.get(i, ""), "最終の答え": text, "決めた方法": by})
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, rows[0].keys())
        w.writeheader()
        w.writerows(rows)

    print(f"\n上位モデルに回した答案：{len(why)} / {len(sheets)} 件")
    for r in rows:
        if r["回した理由"]:
            print(f"  {r['答案']}：{r['回した理由']} → {r['最終の答え'] or 'なし'}（{r['決めた方法']}）")
    print(f"一覧：{OUT}")
    rc.summarize()


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    main()
