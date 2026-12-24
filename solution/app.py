"""画面から画像を選び、モデルごとの読み取り結果を比べる（完成版）。

  streamlit run solution/app.py

アップロードした画像は保存しない。.streamlit/config.toml により、自分の PC からだけ開ける。
"""
import streamlit as st

import run_compare as rc

st.set_page_config(page_title="答案画像の読み取り比較", layout="wide")
st.title("答案画像の読み取り比較")
st.caption("画像は保存しません。氏名など、個人を特定できる情報が写った画像は使わないでください。")

resource, models, detail = rc.settings()


@st.cache_resource
def client(name):
    return rc.make_client(name)


files = st.file_uploader("画像を選ぶ（複数可、40枚まで）", type=["png", "jpg", "jpeg"],
                         accept_multiple_files=True)
chosen = st.multiselect("モデル", models, default=models[:1])
size = st.selectbox("1回に送る枚数", [1, 5, 10, 20, 40],
                    format_func=lambda n: "1枚ずつ" if n == 1 else f"{n}枚")

if st.button("読み取る", type="primary", disabled=not (files and chosen)):
    if len(files) > 40:
        st.error("40枚までにしてください。")
        st.stop()
    # ファイル名には個人名が入ることがあるため、番号だけを記録する
    sheets = [{"id": f"{n:03}", "data": f.getvalue(), "expected": None}
              for n, f in enumerate(files, 1)]
    texts, totals = {}, []
    for model in chosen:
        with st.spinner(f"{model} で読み取っています"):
            result = rc.run(client(resource), model, sheets, size, detail, method="アプリ")
        texts[model] = result["texts"]
        con = rc.connect()
        cost, elapsed = con.execute(
            "SELECT (SELECT SUM(cost_usd) FROM requests WHERE run_id=r.run_id), elapsed_sec"
            " FROM runs r WHERE run_id=?", (result["run_id"],)).fetchone()
        errors = [e for (e,) in con.execute(
            "SELECT error FROM requests WHERE run_id=? AND error IS NOT NULL", (result["run_id"],))]
        con.close()
        totals.append({"モデル": model,
                       "費用（米ドル）": "不明" if cost is None else f"{cost:.6f}",
                       "所要時間（秒）": "中断" if elapsed is None else f"{elapsed:.1f}"})
        for e in errors:
            st.warning(f"{model}：{e}")
    st.subheader("費用と時間")
    st.table(totals)
    st.subheader("読み取り結果")
    for s in sheets:
        left, right = st.columns([1, 2])
        left.image(s["data"], caption=f"答案 {s['id']}")
        right.table([{"モデル": m, "読み取り結果": t.get(s["id"]) or "失敗"} for m, t in texts.items()])
