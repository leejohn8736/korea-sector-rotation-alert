"""KRX 상승률 TOP10 알림 (유가증권+코스닥, 직전 거래일 정규장 기준)"""
import html
import os
import sys

import pandas as pd
import requests

from main import find_trading_days, fetch_krx, title_with_basis, sent_line


def stock_link(code, name):
    code = str(code)
    if len(code) == 12:          # ISIN(KR7...)이면 6자리 단축코드만 추출
        code = code[3:9]
    return f'<a href="https://finance.naver.com/item/main.naver?code={code}">{html.escape(name)}</a>'


def send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print(text)
        return
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                            "disable_web_page_preview": True}, timeout=20)
    if not r.ok:
        print("텔레그램 실패:", r.text, file=sys.stderr)
        sys.exit(1)


def build_message(df, ymd):
    # 가격제한폭(±30%) 초과 종목(신규상장, 정리매매 등)은 제외
    top = (df[(df["volume"] > 0) & (df["rate"] <= 30.5)]
           .sort_values(["rate", "value"], ascending=False)
           .head(10))
    lines = [f"{i}) {stock_link(r.code, r.name)} ({r.rate:.2f}% / {r.value:,.0f}억)"
             for i, r in enumerate(top.itertuples(), 1)]
    return (title_with_basis("🚀 [KRX 상승률 TOP10]", ymd) + "\n"
            "- 거래소: KRX / 시간: 정규장\n"
            + sent_line(ymd) + "\n\n" + "\n".join(lines))


def main():
    days = find_trading_days(1)
    if not days:
        send("⚠️ KRX 데이터를 불러오지 못했습니다. KRX_API_KEY를 확인하세요.")
        sys.exit(1)
    ymd = days[0]
    frames = [fetch_krx(m, ymd) for m in ("유가증권", "코스닥")]
    if any(f.empty for f in frames):
        send("⚠️ 유가증권/코스닥 중 일부 데이터를 불러오지 못했습니다.")
        sys.exit(1)
    send(build_message(pd.concat(frames, ignore_index=True), ymd))


if __name__ == "__main__":
    main()
