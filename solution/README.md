# 完成版

遅れたときの差し替えと、講師の実演に使います。先に見ると仕様から考える練習にならないため、講師の案内があるまで開かないでください。

| ファイル | 内容 | 実行の例（リポジトリの直下で） |
|---|---|---|
| run_compare.py | モデルとまとめ方の比較 | `.\.venv\Scripts\python.exe solution\run_compare.py --limit 5` |
| route.py | 振り分け処理 | `.\.venv\Scripts\python.exe solution\route.py --model gpt-6-luna --batch 10` |
| app.py | 検証用アプリ | `.\.venv\Scripts\python.exe -m streamlit run solution\app.py` |
| specs/ | 仕様と計画の完成例 | |

- run_compare.py と route.py は、リポジトリの直下にコピーしても動きます。route.py を使うときは、run_compare.py も同じ場所に置きます。
- run_compare.py には、ステップ3で加えるまとめ方の比較（`--batch`）も入っています。
- specs の数値（合格ラインなど）は例です。確認結果は、実際に動かした人が書きます。
