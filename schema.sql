-- 計測と判定の記録（results/measurements.db）の決まり。
-- run_compare.py が書き込み、review.py が人の判定を追記する。表と列の名前は変えない。

-- 実行ごと（1つのモデル、1つのまとめ方につき1行）
CREATE TABLE IF NOT EXISTS runs (
  run_id            TEXT PRIMARY KEY,
  started_at        TEXT NOT NULL,     -- 開始時刻（ISO 8601）
  model             TEXT NOT NULL,     -- デプロイ名
  method            TEXT NOT NULL,     -- まとめ方：個別、5枚ずつ、40枚一括 など
  batch_size        INTEGER NOT NULL,  -- 1回の依頼に載せる枚数。個別は 1
  sheet_count       INTEGER NOT NULL,  -- 答案の枚数
  image_detail      TEXT NOT NULL,     -- original か high
  reasoning_effort  TEXT NOT NULL,
  concurrency       INTEGER NOT NULL,  -- 同時実行数
  input_usd_per_1m  REAL NOT NULL,     -- 使った単価
  output_usd_per_1m REAL NOT NULL,
  elapsed_sec       REAL               -- 全体の所要時間。途中で止まった実行は空欄
);

-- リクエストごと
CREATE TABLE IF NOT EXISTS requests (
  run_id             TEXT NOT NULL REFERENCES runs(run_id),
  request_no         INTEGER NOT NULL,
  response_id        TEXT,
  status             TEXT NOT NULL,    -- 成功、失敗
  latency_sec        REAL,             -- 成功した1回の応答時間
  retry_count        INTEGER NOT NULL DEFAULT 0,
  image_count        INTEGER NOT NULL,
  input_tokens       INTEGER,          -- 応答の usage の値。取れないときは空欄
  cached_tokens      INTEGER,
  cache_write_tokens INTEGER,
  output_tokens      INTEGER,
  reasoning_tokens   INTEGER,          -- output_tokens の内数
  cost_usd           REAL,
  cost_note          TEXT,             -- キャッシュが使われたときは「要確認」
  error              TEXT,             -- エラー、番号の抜けや重複の内容
  PRIMARY KEY (run_id, request_no)
);

-- 答案ごと
CREATE TABLE IF NOT EXISTS answers (
  run_id       TEXT NOT NULL REFERENCES runs(run_id),
  request_no   INTEGER NOT NULL,
  sheet_id     TEXT NOT NULL,          -- 001 など。画像は data/images/001.png
  position     INTEGER NOT NULL,       -- 依頼の中での順番（1から）
  width        INTEGER,
  height       INTEGER,
  expected     TEXT,                   -- 正解。ないときは空欄
  recognized   TEXT,                   -- 読み取り結果。失敗のときは空欄
  auto_result  TEXT,                   -- 一致、不一致、判読不能、失敗
  human_result TEXT,                   -- 正しい、誤り、保留。未確認は空欄
  reviewed_at  TEXT,
  PRIMARY KEY (run_id, sheet_id)
);
