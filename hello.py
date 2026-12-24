"""接続確認。見本の答案を1枚ずつ3モデルに送り、使える画像の詳細度を .env に書き込む。

使い方：.venv の Python で hello.py を実行する。変更は不要。
接続の確認だけなので、結果は measurements.db に記録しない。
"""
import base64
import os
import sys
from pathlib import Path

from azure.identity import AzureCliCredential, get_bearer_token_provider
from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, OpenAI

ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".env"
SAMPLE = ROOT / "data" / "images" / "001.png"
PROMPT = "画像に書かれている文字をそのまま書き写してください。推測で直さず、文字だけを返してください。"
CANDIDATES = ["original", "high"]  # この順に試す

HINTS = {
    401: "サインインの問題です。az login をやり直してください。",
    403: "権限の問題です。Foundry User の割り当てを確認し、直後なら数分待ってください。",
    404: "リソース名かモデル名（デプロイ名）が違う可能性があります。.env を確認してください。",
    429: "混雑しています。少し待ってから、もう一度実行してください。",
}


class DetailRejected(Exception):
    """画像の詳細度の指定が理由で拒否された。"""


def write_env(key, value):
    lines = ENV.read_text(encoding="utf-8-sig").splitlines()
    kept = [x for x in lines if not x.strip().startswith(key + "=")]
    ENV.write_text("\n".join(kept + [f"{key}={value}"]) + "\n", encoding="utf-8")


def ask(client, model, detail):
    data = base64.b64encode(SAMPLE.read_bytes()).decode()
    try:
        return client.responses.create(
            model=model,
            reasoning={"effort": "low"},
            store=False,
            input=[{"role": "user", "content": [
                {"type": "input_text", "text": PROMPT},
                {"type": "input_image", "image_url": f"data:image/png;base64,{data}", "detail": detail},
            ]}],
        )
    except APIStatusError as e:
        text = str(e).lower()
        # 401、403、429、5xx は詳細度の問題ではないので切り替えない
        if e.status_code == 400 and ("detail" in text or f"'{detail}'" in text):
            raise DetailRejected(str(e)) from e
        raise


def main():
    if not ENV.exists():
        sys.exit(".env がありません。.env.example をコピーして .env を作ってください。")
    load_dotenv(ENV, override=True, encoding="utf-8-sig")
    resource = (os.getenv("FOUNDRY_RESOURCE_NAME") or "").strip()
    if not resource:
        sys.exit(".env の FOUNDRY_RESOURCE_NAME に Foundry リソース名を入れてください。")
    models = [m.strip() for m in (os.getenv("MODELS") or "").split(",") if m.strip()]
    if not models:
        sys.exit(".env の MODELS に、比べるモデルを入れてください。")

    token = get_bearer_token_provider(
        AzureCliCredential(process_timeout=60), "https://ai.azure.com/.default")
    client = OpenAI(base_url=f"https://{resource}.openai.azure.com/openai/v1/",
                    api_key=token, max_retries=0, timeout=120)

    for detail in CANDIDATES:
        print(f"画像の詳細度 {detail} で試します。")
        try:
            for model in models:
                r = ask(client, model, detail)
                print(f"  {model}：返事「{r.output_text.strip()}」"
                      f" 入力 {r.usage.input_tokens} / 出力 {r.usage.output_tokens} トークン")
        except DetailRejected as e:
            print(f"  {model} が詳細度 {detail} を受け付けませんでした：{e}")
            continue
        except APIStatusError as e:
            hint = HINTS.get(e.status_code, "エラーの内容を残して、講師を呼んでください。")
            sys.exit(f"  {model} でエラー {e.status_code}：{hint}\n  {e}")
        except APIConnectionError as e:
            sys.exit(f"  接続できませんでした。ネットワークとリソース名を確認してください。\n  {e}")
        write_env("IMAGE_DETAIL", detail)
        print(f"IMAGE_DETAIL={detail} を .env に書き込みました。全モデルでこの値を使います。")
        return
    write_env("IMAGE_DETAIL", "")
    sys.exit("original も high も使えませんでした。上のエラーを残して、講師を呼んでください。")


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    main()
