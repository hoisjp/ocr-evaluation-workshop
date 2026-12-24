"""答案画像の読み取りを、モデルとまとめ方ごとに比べる（完成版）。

  python run_compare.py --limit 5                     先頭の5枚を全モデルで1枚ずつ
  python run_compare.py                               40枚を全モデルで1枚ずつ
  python run_compare.py --models gpt-6-luna --batch 5 10 40   まとめ方の比較
  python run_compare.py --summary                     集計表だけを作り直す

このファイルは、リポジトリの直下にコピーしても、solution の中のままでも動く。
"""
import argparse
import base64
import csv
import io
import json
import os
import sqlite3
import statistics
import sys
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from azure.identity import AzureCliCredential, get_bearer_token_provider
from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, OpenAI
from PIL import Image

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "schema.sql").exists())
DB = ROOT / "results" / "measurements.db"
SUMMARY = ROOT / "results" / "summary.csv"
EFFORT = "low"
CONCURRENCY = 4
MAX_RETRY = 3
UNREADABLE = "判読不能"
RULE = ("書かれている文字をそのまま書き写してください。推測で直さないでください。"
        f"読めなければ「{UNREADABLE}」としてください。")
PROMPT_SINGLE = f"画像は答案1枚です。{RULE}文字だけを返し、説明は付けないでください。"
PROMPT_BATCH = (f"複数の答案画像を読みます。各画像の直前に、その答案の番号を書いています。{RULE}"
                "番号ごとに、直後の画像に書かれた文字だけを対応させてください。"
                "すべての番号を1回ずつ、送った順に返してください。")
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answers"],
    "properties": {"answers": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "text"],
        "properties": {"id": {"type": "string"}, "text": {"type": "string"}}}}},
}
# prompt_cache_options を受け付けない、GPT-5.6 より前のモデル
OLD_MODELS = ("gpt-4", "gpt-5-", "gpt-5.1", "gpt-5.2", "gpt-5.3", "gpt-5.4", "gpt-5.5")


def settings():
    load_dotenv(ROOT / ".env", override=True, encoding="utf-8-sig")
    resource = (os.getenv("FOUNDRY_RESOURCE_NAME") or "").strip()
    detail = (os.getenv("IMAGE_DETAIL") or "").strip()
    models = [m.strip() for m in (os.getenv("MODELS") or "").split(",") if m.strip()]
    if not resource or not models:
        sys.exit(".env の FOUNDRY_RESOURCE_NAME と MODELS を確認してください。")
    if detail not in ("original", "high"):
        sys.exit(".env の IMAGE_DETAIL が決まっていません。先に hello.py を実行してください。")
    return resource, models, detail


def make_client(resource):
    token = get_bearer_token_provider(
        AzureCliCredential(process_timeout=60), "https://ai.azure.com/.default")
    token()  # サインインの確認を先に済ませ、応答時間に混ぜない
    return OpenAI(base_url=f"https://{resource}.openai.azure.com/openai/v1/",
                  api_key=token, max_retries=0, timeout=300)


def load_prices():
    with open(ROOT / "prices.csv", encoding="utf-8-sig", newline="") as f:
        return {r["model"]: (float(r["input_usd_per_1m"]), float(r["output_usd_per_1m"]))
                for r in csv.DictReader(f)}


def load_sheets(limit=None):
    with open(ROOT / "data" / "answers.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))[:limit]
    return [{"id": r["id"], "path": ROOT / "data" / "images" / r["image"],
             "expected": r["answer"]} for r in rows]


def connect():
    DB.parent.mkdir(exist_ok=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return con


def insert(con, table, row):
    with con:
        con.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                    list(row.values()))


def same_text(a, b):
    """採点ルール：全角と半角は同じ、前後の空白は無視。"""
    n = lambda s: unicodedata.normalize("NFKC", s).strip()
    return n(a) == n(b)


def auto_result(text, expected):
    if text is None:
        return "失敗"
    if text == UNREADABLE:
        return UNREADABLE
    if expected is None:
        return None
    return "一致" if same_text(text, expected) else "不一致"


def load_image(sheet):
    data = sheet["data"] if "data" in sheet else sheet["path"].read_bytes()
    with Image.open(io.BytesIO(data)) as im:
        size, mime = im.size, Image.MIME[im.format]
    return f"data:{mime};base64,{base64.b64encode(data).decode()}", size


def build_request(model, detail, group, images, batch):
    content = [{"type": "input_text", "text": PROMPT_BATCH if batch else PROMPT_SINGLE}]
    for sheet, (url, _) in zip(group, images):
        if batch:
            content.append({"type": "input_text", "text": f"答案 {sheet['id']}"})
        content.append({"type": "input_image", "image_url": url, "detail": detail})
    req = {"model": model, "input": [{"role": "user", "content": content}],
           "reasoning": {"effort": EFFORT}, "store": False}
    if batch:
        req["text"] = {"format": {"type": "json_schema", "name": "answers",
                                  "strict": True, "schema": SCHEMA}}
    if not model.startswith(OLD_MODELS):
        req["extra_body"] = {"prompt_cache_options": {"mode": "explicit"}}  # キャッシュを使わない
    return req


def parse(group, output, batch):
    """読み取り結果を {番号: 文字} にし、番号の問題も返す。"""
    if not batch:
        return {group[0]["id"]: output.strip()}, {}
    ids = [s["id"] for s in group]
    try:
        items = json.loads(output)["answers"]
    except (ValueError, KeyError, TypeError):
        return {}, {"形式の誤り": ids}
    found = {}
    for x in items:
        key = str(x["id"]).replace("答案", "").strip()
        found.setdefault(key, []).append(x["text"].strip())
    problems = {
        "番号の抜け": [i for i in ids if i not in found],
        "番号の重複": [i for i in ids if len(found.get(i, [])) > 1],
        "番号の余分": [i for i in found if i not in ids],
    }
    texts = {i: found[i][0] for i in ids if len(found.get(i, [])) == 1}
    return texts, {k: v for k, v in problems.items() if v}


def call(client, no, req, group, batch, price, stop):
    """1リクエストを送る。429 だけ、間隔を空けて最大3回やり直す。"""
    rec = {"request_no": no, "status": "失敗", "retry_count": 0, "image_count": len(group)}
    while True:
        start = time.perf_counter()
        try:
            r = client.responses.create(**req)
            latency = time.perf_counter() - start
            break
        except APIStatusError as e:
            if e.status_code == 429 and rec["retry_count"] < MAX_RETRY and not stop.is_set():
                rec["retry_count"] += 1
                try:
                    wait = float(e.response.headers.get("retry-after", ""))
                except ValueError:
                    wait = 5 * 2 ** (rec["retry_count"] - 1)
                print(f"  混雑のため {wait:.0f} 秒待ってやり直します（リクエスト {no}、{rec['retry_count']}回目）")
                time.sleep(wait)
                continue
            rec["error"] = f"{e.status_code}: {e}"
            # 権限、設定、枚数の上限などは、続けても同じ結果になるので止める
            if e.status_code in (400, 401, 403, 404) and getattr(e, "code", None) != "content_filter":
                stop.set()
            return rec, {}, {}
        except APIConnectionError as e:
            rec["error"] = f"接続エラー: {e}"
            return rec, {}, {}

    rec["response_id"] = r.id
    u = r.usage
    if u:
        ind, outd = u.input_tokens_details, u.output_tokens_details
        rec.update(
            input_tokens=u.input_tokens, output_tokens=u.output_tokens,
            cached_tokens=getattr(ind, "cached_tokens", None),
            cache_write_tokens=getattr(ind, "cache_write_tokens", None),
            reasoning_tokens=getattr(outd, "reasoning_tokens", None),
            cost_usd=(u.input_tokens * price[0] + u.output_tokens * price[1]) / 1_000_000)
        if rec["cached_tokens"] or rec["cache_write_tokens"]:
            rec["cost_note"] = "要確認"
    if r.status != "completed":
        rec["error"] = f"応答が途中で終わりました（{r.status}）"
        return rec, {}, {}
    rec.update(status="成功", latency_sec=latency)
    texts, problems = parse(group, r.output_text, batch)
    if problems:
        rec["error"] = "、".join(f"{k} {' '.join(v)}" for k, v in problems.items())
    return rec, texts, problems


def method_name(batch_size, count):
    if batch_size == 1:
        return "個別"
    return f"{batch_size}枚一括" if batch_size >= count else f"{batch_size}枚ずつ"


def run(client, model, sheets, batch_size, detail, method=None):
    """1つのモデル、1つのまとめ方で実行して記録する。途中で止めたら stopped が True。"""
    prices = load_prices()
    if model not in prices:
        sys.exit(f"prices.csv に {model} の単価がありません。")
    price, batch = prices[model], batch_size > 1
    con = connect()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    method = method or method_name(batch_size, len(sheets))
    insert(con, "runs", {
        "run_id": run_id, "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "model": model, "method": method, "batch_size": batch_size, "sheet_count": len(sheets),
        "image_detail": detail, "reasoning_effort": EFFORT, "concurrency": CONCURRENCY,
        "input_usd_per_1m": price[0], "output_usd_per_1m": price[1]})
    print(f"{model} / {method}：{len(sheets)}枚を実行します（実行ID {run_id}）")

    groups = [sheets[i:i + batch_size] for i in range(0, len(sheets), batch_size)]
    stop, results, all_problems = threading.Event(), {}, {}

    def work(no, group):
        images = [load_image(s) for s in group]
        if stop.is_set():
            return no, group, images, None, {}, {}
        req = build_request(model, detail, group, images, batch)
        return (no, group, images, *call(client, no, req, group, batch, price, stop))

    start = time.perf_counter()
    with ThreadPoolExecutor(CONCURRENCY) as pool:
        for f in as_completed([pool.submit(work, n, g) for n, g in enumerate(groups, 1)]):
            no, group, images, rec, texts, problems = f.result()
            elapsed = time.perf_counter() - start
            if rec:
                insert(con, "requests", {"run_id": run_id, **rec})
                if rec.get("error"):
                    print(f"  リクエスト {no}：{rec['error']}")
            for k, ids in problems.items():
                for i in ids:
                    all_problems[i] = k
            for pos, (s, (_, size)) in enumerate(zip(group, images), 1):
                text = texts.get(s["id"])
                results[s["id"]] = text
                insert(con, "answers", {
                    "run_id": run_id, "request_no": no, "sheet_id": s["id"], "position": pos,
                    "width": size[0], "height": size[1], "expected": s["expected"],
                    "recognized": text, "auto_result": auto_result(text, s["expected"])})
    if stop.is_set():
        print("  エラーのため止めました。送っていない答案は「失敗」と記録しています。")
    else:
        with con:
            con.execute("UPDATE runs SET elapsed_sec=? WHERE run_id=?", (elapsed, run_id))
    con.close()
    warn_shift(sheets, results)
    return {"run_id": run_id, "texts": results, "problems": all_problems, "stopped": stop.is_set()}


def warn_shift(sheets, results):
    """答えが隣の答案の正解と同じなら、取り違えの疑いとして知らせる。"""
    bad = []
    for i, s in enumerate(sheets):
        text = results.get(s["id"])
        if text is None or s["expected"] is None or same_text(text, s["expected"]):
            continue
        near = [sheets[j]["expected"] for j in (i - 1, i + 1) if 0 <= j < len(sheets)]
        if any(same_text(text, n) for n in near):
            bad.append(s["id"])
    if bad:
        print("  注意：隣の答案の答えとずれている疑いがあります：" + "、".join(bad))


def pick_runs(con):
    """モデルとまとめ方ごとに、最後まで終わった実行を優先し、枚数が最も多く新しいもの（review.py と同じ）。"""
    rows = con.execute(
        "SELECT * FROM runs WHERE run_id IN (SELECT run_id FROM answers WHERE expected IS NOT NULL)"
        " ORDER BY started_at, rowid").fetchall()
    rank = lambda r: (r["elapsed_sec"] is not None, r["sheet_count"])
    best = {}
    for r in rows:
        key = (r["model"], r["method"])
        if r["image_detail"] == rows[-1]["image_detail"] and (
                key not in best or rank(r) >= rank(best[key])):
            best[key] = r
    return list(best.values())


def summarize():
    con = connect()
    table = []
    for r in pick_runs(con):
        ans = con.execute("SELECT * FROM answers WHERE run_id=?", (r["run_id"],)).fetchall()
        req = con.execute("SELECT * FROM requests WHERE run_id=?", (r["run_id"],)).fetchall()
        live = [a for a in ans if a["auto_result"] != "失敗"]
        unchecked = [a for a in live if a["human_result"] is None]
        hold = sum(a["human_result"] == "保留" for a in live)
        right = sum(a["human_result"] == "正しい" for a in live)
        right += sum(a["auto_result"] == "一致" for a in unchecked)
        rate = f"{right / len(ans):.1%}" + ("（暫定）" if unchecked or hold else "")
        costs = [q["cost_usd"] for q in req if q["cost_usd"] is not None]
        cost = f"{sum(costs):.6f}" if costs else ""
        if cost and (len(costs) < len(req) or any(q["cost_note"] for q in req)):
            cost += "（要確認）"
        times = [q["latency_sec"] for q in req if q["latency_sec"] is not None]
        total = lambda c: sum(q[c] or 0 for q in req)
        table.append({
            "モデル": r["model"], "まとめ方": r["method"], "リクエスト数": len(req),
            "正解率（人の判定）": rate, "確認済みの件数": len(live) - len(unchecked),
            "判読不能の件数": sum(a["auto_result"] == UNREADABLE for a in ans),
            "失敗の件数": len(ans) - len(live),
            "入力トークン": total("input_tokens"), "出力トークン": total("output_tokens"),
            "費用（米ドル）": cost,
            "全体の所要時間（秒）": "" if r["elapsed_sec"] is None else f"{r['elapsed_sec']:.1f}",
            "応答時間の中央値（秒）": f"{statistics.median(times):.2f}" if times else ""})
    con.close()
    if not table:
        sys.exit("集計する記録がありません。")
    with open(SUMMARY, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, table[0].keys())
        w.writeheader()
        w.writerows(table)
    print("\n" + " | ".join(table[0]))
    for t in table:
        print(" | ".join(str(v) for v in t.values()))
    print(f"集計表：{SUMMARY}")


def main():
    p = argparse.ArgumentParser(description="答案画像の読み取り比較")
    p.add_argument("--limit", type=int, help="先頭の何枚を使うか。省略すると全部")
    p.add_argument("--models", nargs="+", help="省略すると .env の MODELS")
    p.add_argument("--batch", nargs="+", type=int, default=[1], choices=[1, 5, 10, 20, 40],
                   help="1回の依頼に載せる枚数。1 は個別")
    p.add_argument("--summary", action="store_true", help="モデルを呼ばず、集計表だけを作り直す")
    a = p.parse_args()
    if not a.summary:
        resource, models, detail = settings()
        client, sheets = make_client(resource), load_sheets(a.limit)
        for model in a.models or models:
            for size in a.batch:
                if run(client, model, sheets, size, detail)["stopped"]:
                    summarize()
                    sys.exit("エラーの内容を確認してください。")
    summarize()


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    main()
