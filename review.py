"""人が読み取り結果を判定するための確認画面。

  python review.py            確認画面を作ってブラウザーで開く
  python review.py --import   保存した判定を measurements.db に取り込む
  python review.py --import ファイル名   ファイルを指定して取り込む

判定は人だけが行う。このプログラムは、自動照合の結果を判定として書き込まない。
"""
import argparse
import html
import json
import random
import sqlite3
import sys
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "results" / "measurements.db"
PAGE = ROOT / "results" / "review.html"
CHOICES = ("正しい", "誤り", "保留")
SAMPLE_SIZE = 10  # 自動照合で一致した答えから、今日確認する件数


def connect():
    if not DB.exists():
        sys.exit("results/measurements.db がありません。先に比較を実行してください。")
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con


def target_runs(con):
    """モデルとまとめ方ごとに、最後まで終わった実行を優先し、枚数が最も多く新しいものを選ぶ。"""
    rows = con.execute(
        "SELECT * FROM runs WHERE run_id IN"
        " (SELECT run_id FROM answers WHERE expected IS NOT NULL)"
        " ORDER BY started_at, rowid").fetchall()
    if not rows:
        sys.exit("確認する答えがありません。")
    detail = rows[-1]["image_detail"]  # 詳細度が違う結果は混ぜない
    rank = lambda r: (r["elapsed_sec"] is not None, r["sheet_count"])
    best = {}
    for r in rows:
        key = (r["model"], r["method"])
        if r["image_detail"] == detail and (
                key not in best or rank(r) >= rank(best[key])):
            best[key] = r
    return list(best.values())


def pick(run_id, answers):
    """今日確認する答え。不一致と判読不能は全件、一致は無作為に10件。"""
    must = {a["sheet_id"] for a in answers if a["auto_result"] in ("不一致", "判読不能")}
    same = [a["sheet_id"] for a in answers if a["auto_result"] == "一致"]
    # 開き直しても同じ答えが選ばれるよう、実行IDを乱数の種にする
    return must, set(random.Random(run_id).sample(same, min(SAMPLE_SIZE, len(same))))


def build(con):
    today, rest, failed = [], [], []
    for run in target_runs(con):
        answers = con.execute(
            "SELECT * FROM answers WHERE run_id=? ORDER BY sheet_id", (run["run_id"],)).fetchall()
        must, sample = pick(run["run_id"], answers)
        for a in answers:
            item = (run, a)
            if a["auto_result"] == "失敗":
                failed.append(item)
            elif a["sheet_id"] in must:
                today.append((a["human_result"] is not None, 0, *item))
            elif a["sheet_id"] in sample:
                today.append((a["human_result"] is not None, 1, *item))
            else:
                rest.append(item)
    # 未判定を先に、その中では不一致と判読不能を先に並べる
    today = [x[2:] for x in sorted(today, key=lambda x: x[:2])]

    def row(run, a):
        e = lambda v: html.escape("" if v is None else str(v))
        key = f'{run["run_id"]}|{a["sheet_id"]}'
        if a["auto_result"] == "失敗":
            buttons = "判定不要（失敗）"
        else:
            buttons = "".join(
                f'<label><input type="radio" name="{e(key)}" value="{c}"'
                f'{" checked" if a["human_result"] == c else ""}>{c}</label>' for c in CHOICES)
        return (f'<tr><td>{e(a["sheet_id"])}</td>'
                f'<td><img src="../data/images/{e(a["sheet_id"])}.png" alt="答案 {e(a["sheet_id"])}"></td>'
                f'<td class="t">{e(a["recognized"])}</td><td class="t">{e(a["expected"])}</td>'
                f'<td>{e(a["auto_result"])}</td><td>{e(run["model"])}<br>{e(run["method"])}</td>'
                f'<td class="j">{buttons}</td></tr>')

    head = ("<tr><th>番号</th><th>画像</th><th>モデルの答え</th><th>正解の一覧</th>"
            "<th>自動照合（参考）</th><th>モデル、まとめ方</th><th>人の判定</th></tr>")
    table = lambda items: f"<table>{head}{''.join(row(*i) for i in items)}</table>"
    page = TEMPLATE.replace("%TODAY_N%", str(len(today))).replace("%REST_N%", str(len(rest)))
    page = page.replace("%FAILED_N%", str(len(failed)))
    page = page.replace("%TODAY%", table(today)).replace("%REST%", table(rest))
    page = page.replace("%FAILED%", table(failed))
    PAGE.write_text(page, encoding="utf-8")
    print(f"今日確認する答え {len(today)} 件、残り {len(rest)} 件、失敗 {len(failed)} 件")
    print(f"確認画面：{PAGE}")
    if not webbrowser.open(PAGE.as_uri()):
        print("自動で開かないときは、上のファイルをブラウザーで開いてください。")


def import_file(con, name):
    if name:
        path = Path(name)
    else:
        found = [p for d in (Path.home() / "Downloads", ROOT / "results") if d.is_dir()
                 for p in d.glob("review_result*.json")]
        if not found:
            sys.exit("判定のファイル（review_result…json）が見つかりません。確認画面で「判定を保存」を押し、"
                     "保存先が違うときは --import の後にファイル名を付けてください。")
        path = max(found, key=lambda p: p.stat().st_mtime)
    if not path.is_file():
        sys.exit(f"ファイルが見つかりません：{path}")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    counts, unknown = dict.fromkeys(CHOICES, 0), 0
    with con:
        for key, value in data["judgments"].items():
            run_id, sheet_id = key.rsplit("|", 1)
            if value not in CHOICES:
                sys.exit(f"判定の値が正しくありません：{value}")
            # 前と同じ判定なら、確認時刻はそのまま残す
            hit = con.execute(
                "UPDATE answers SET reviewed_at=CASE WHEN human_result IS ? THEN reviewed_at ELSE ? END,"
                " human_result=? WHERE run_id=? AND sheet_id=? AND auto_result<>'失敗'",
                (value, now, value, run_id, sheet_id)).rowcount
            if hit:
                counts[value] += 1
            else:
                unknown += 1
    print(f"取り込んだファイル：{path}（{data.get('saved_at', '保存時刻不明')} に保存）")
    print("、".join(f"{k} {v} 件" for k, v in counts.items()))
    if unknown:
        print(f"注意：この measurements.db にない判定が {unknown} 件あり、取り込みませんでした。")
    print("続けて results/summary.csv を作り直してください。")


TEMPLATE = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8"><title>読み取り結果の確認</title>
<style>
body{font-family:"Yu Gothic UI","Meiryo",sans-serif;margin:0 24px 40px;color:#222}
header{position:sticky;top:0;background:#fff;padding:12px 0;border-bottom:1px solid #999;z-index:1}
h1{font-size:20px;margin:0 0 6px} h2{font-size:17px;margin:24px 0 8px}
button{font-size:16px;padding:8px 20px} table{border-collapse:collapse;width:100%}
th,td{border:1px solid #ccc;padding:6px 8px;text-align:left} th{background:#f2f2f2}
img{width:320px;max-width:32vw;display:block} .t{font-size:22px} .j label{display:block;padding:3px 0}
tr.done{background:#eef6ee} summary{font-size:17px;margin:24px 0 8px;cursor:pointer}
</style></head><body>
<header><h1>読み取り結果の確認</h1>
画像とモデルの答えを見比べて判定します。自動照合は参考です。
<p style="margin:6px 0"><button id="save">判定を保存</button> <span id="count"></span></p></header>
<h2>今日確認する分（%TODAY_N% 件）</h2><div id="today">%TODAY%</div>
<details><summary>残りの答え（%REST_N% 件。時間があれば確認）</summary>%REST%</details>
<details><summary>失敗した答え（%FAILED_N% 件。判定は不要）</summary>%FAILED%</details>
<script>
const all = () => [...document.querySelectorAll("input:checked")];
const total = document.querySelectorAll("#today .j").length;
function update() {
  document.querySelectorAll("tr").forEach(r => r.classList.toggle("done", !!r.querySelector("input:checked")));
  document.getElementById("count").textContent =
    `今日の分 ${document.querySelectorAll("#today input:checked").length} / ${total} 件、合計 ${all().length} 件を判定済み`;
}
const KEY = "review:" + location.pathname;
const collect = () => Object.fromEntries(all().map(i => [i.name, i.value]));
try {
  const old = JSON.parse(localStorage.getItem(KEY) || "{}");
  document.querySelectorAll("input").forEach(i => { if (old[i.name] === i.value) i.checked = true; });
} catch (e) {}
document.addEventListener("change", () => {
  update();
  try { localStorage.setItem(KEY, JSON.stringify(collect())); } catch (e) {}
});
document.getElementById("save").onclick = () => {
  const body = JSON.stringify({saved_at: new Date().toLocaleString("ja-JP"), judgments: collect()}, null, 1);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([body], {type: "application/json"}));
  a.download = "review_result.json";
  a.click();
  alert("ダウンロード フォルダーに保存しました。続けて Copilot に取り込みを依頼してください。");
};
update();
</script></body></html>
"""

if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(description="読み取り結果の確認画面")
    p.add_argument("--import", dest="file", nargs="?", const="", help="保存した判定を取り込む")
    args = p.parse_args()
    db = connect()
    if args.file is None:
        build(db)
    else:
        import_file(db, args.file)
    db.close()
