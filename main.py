"""테마·대장주 + 거래대금 TOP 10 알림 (네이버 증권 비공식 API)"""
import datetime as dt
import html
import os
import re
import sys
import time

import requests

KST = dt.timezone(dt.timedelta(hours=9))
BASE = "https://stock.naver.com/api"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://stock.naver.com/"}

THEME_COUNT = 7           # 보낼 테마 수
STOCK_COUNT = 3           # 테마별 대장주 수
TOP10_COUNT = 10          # 거래대금 TOP 10 종목 수
TARGET_SLOTS = {(9, 20), (18, 7)}  # 매일 09:20, 18:07 KST


def get_items(path, params):
    for attempt in range(3):
        try:
            r = requests.get(BASE + path, params=params, headers=HEADERS, timeout=20)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, list):
                return data
            for key in ("items", "content", "stocks"):
                if isinstance(data.get(key), list):
                    return data[key]
            print(f"[네이버] 목록 없음: {path} 키={list(data)}", file=sys.stderr)
            return []
        except Exception as e:
            print(f"[네이버] {path} 실패({attempt + 1}/3): {e}", file=sys.stderr)
            time.sleep(2)
    return []


def pick(d, *keys):
    """응답 필드 이름이 다를 수 있어 후보를 차례로 찾는다(대소문자 무시, krx 하위 포함)"""
    flat = {}
    for src in (d, d.get("price"), d.get("krx")):
        if isinstance(src, dict):
            for k, v in src.items():
                flat.setdefault(k.lower(), v)
    for k in keys:
        v = flat.get(k.lower())
        if v not in (None, "") and not isinstance(v, (dict, list)):
            return v
    return None


def num(v):
    try:
        return float(re.sub(r"[^0-9.\-]", "", str(v)))
    except ValueError:
        return None


def change_rate(d):
    return num(pick(d, "changeRate", "prevChangeRate", "fluctuationsRatio", "fluctuationRate"))


def _log(x):
    from math import log10
    return log10(max(x, 1e-9))


def value_eok(d):
    """거래대금(억원). 단위(원/천원/백만원/억원)는 현재가×거래량과 비교해 판별"""
    raw = num(pick(d, "tradingValue", "accumulatedTradingValue", "accAmount",
                   "accumulatedTradingAmount", "tradeAmount"))
    if raw is None:
        return None
    price = num(pick(d, "nowPrice", "currentPrice", "closePrice", "tradePrice"))
    volume = num(pick(d, "tradingVolume", "accumulatedTradingVolume", "accQuant", "tradeVolume"))
    scale = 1.0
    if raw and price and volume:
        ratio = price * volume / raw
        scale = min((1.0, 1e3, 1e6, 1e8), key=lambda s: abs(_log(ratio) - _log(s)))
    return raw * scale / 1e8


def parse_stock(d):
    code = str(pick(d, "itemCode", "stockCode", "code") or "")
    name = pick(d, "itemName", "stockName", "name")
    rate = change_rate(d)
    if not code or not name or rate is None:
        return None
    return {
        "code": code[-6:],
        "name": str(name),
        "rate": rate,
        "value": value_eok(d),
    }


def fetch_themes():
    ranking = get_items(
        "/stockSecurity/rankings/v2/domestic/themes",
        {"sortType": "changeRate", "size": 30, "period": "daily"},
    )
    result = []
    for t in ranking:
        no = pick(t, "no", "code", "themeCode", "themeNo")
        name = pick(t, "name", "themeName", "title")
        if no is None or name is None:
            print(f"[네이버] 테마 필드 확인 필요: {t}", file=sys.stderr)
            continue
        rows = get_items(
            f"/domestic/market/theme/{no}/stocklist",
            {"sortType": "changeRate", "sortDirection": "desc", "size": 100},
        )
        stocks = [s for s in map(parse_stock, rows) if s]
        if rows and not stocks:
            print(f"[네이버] 종목 필드 확인 필요: {rows[0]}", file=sys.stderr)
        stocks = [s for s in stocks if s["value"] != 0]
        if len(stocks) < STOCK_COUNT:
            continue
        rate = change_rate(t)
        if rate is None:
            rate = sum(s["rate"] for s in stocks) / len(stocks)
        stocks.sort(key=lambda s: s["rate"], reverse=True)
        result.append({"name": str(name), "rate": rate, "stocks": stocks[:STOCK_COUNT]})
        if len(result) == THEME_COUNT:
            break
        time.sleep(0.3)
    return result


def fetch_top10():
    """국내 거래대금 상위 TOP 10 조회"""
    candidates = []
    for path, params in (
        ("/stockSecurity/rankings/v2/domestic/tradingValue", {"size": 30}),
        ("/domestic/market/topTradingValue", {"size": 30}),
    ):
        rows = get_items(path, params)
        parsed = [s for s in map(parse_stock, rows) if s and s["value"] is not None]
        if parsed:
            candidates = parsed
            break

    if not candidates:
        ranking = get_items(
            "/stockSecurity/rankings/v2/domestic/themes",
            {"sortType": "changeRate", "size": 15, "period": "daily"},
        )
        seen = {}
        for t in ranking:
            no = pick(t, "no", "code", "themeCode", "themeNo")
            if no is None:
                continue
            rows = get_items(
                f"/domestic/market/theme/{no}/stocklist",
                {"sortType": "tradingValue", "sortDirection": "desc", "size": 30},
            )
            for s in map(parse_stock, rows):
                if s and s["value"] is not None:
                    prev = seen.get(s["code"])
                    if prev is None or s["value"] > prev["value"]:
                        seen[s["code"]] = s
            time.sleep(0.2)
        candidates = list(seen.values())

    candidates.sort(key=lambda s: s["value"], reverse=True)
    return candidates[:TOP10_COUNT]


def build_message(themes, top10, now):
    slot_label = "오전 정규장" if now.hour < 12 else "장 마감 후"
    lines = [
        f"📊 <b>테마·대장주 &amp; 거래대금 TOP 10</b> ({slot_label})",
        f"{now:%Y-%m-%d %H:%M} KST 기준 · 누적 거래대금",
    ]

    if top10:
        lines.append(f"\n💰 <b>거래대금 상위 TOP {len(top10)}</b>")
        for idx, s in enumerate(top10, 1):
            url = f"https://stock.naver.com/domestic/stock/{s['code']}"
            val_str = f"{s['value']:,.1f}억 원"
            lines.append(
                f"{idx}. <a href=\"{url}/price\">{html.escape(s['name'])}</a> | "
                f"{s['rate']:+.2f}% | {val_str}"
            )

    for i, t in enumerate(themes, 1):
        lines.append(f"\n<b>{i}. {html.escape(t['name'])} | {t['rate']:+.2f}%</b>")
        for s in t["stocks"]:
            url = f"https://stock.naver.com/domestic/stock/{s['code']}"
            value = "-" if s["value"] is None else f"{s['value']:,.1f}억 원"
            lines.append(
                f"- <a href=\"{url}/price\">{html.escape(s['name'])}</a> | "
                f"{s['rate']:+.2f}% | {value} | <a href=\"{url}/news\">뉴스</a>"
            )
    return "\n".join(lines)


def send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print(text)
        return

    limit = 3900
    chunks = []
    cur = ""
    for ln in text.split("\n"):
        if len(cur) + len(ln) + 1 > limit:
            chunks.append(cur)
            cur = ""
        cur += ln + "\n"
    if cur:
        chunks.append(cur)

    for part in chunks:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": part,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        if not r.ok:
            print("텔레그램 실패:", r.text, file=sys.stderr)
            sys.exit(1)
        time.sleep(0.5)


def should_run_now(now):
    if os.environ.get("FORCE_SEND") == "1":
        return True
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        return True
    cur_mins = now.hour * 60 + now.minute
    return any(abs(cur_mins - (h * 60 + m)) <= 3 for h, m in TARGET_SLOTS)


def main():
    now = dt.datetime.now(KST)
    if not should_run_now(now):
        print(f"현재 시각 {now:%H:%M} KST는 지정 발송 시각(09:20, 18:07)이 아니므로 건너뜁니다.")
        return

    themes = fetch_themes()
    top10 = fetch_top10()
    if not themes and not top10:
        send("⚠️ 테마 및 TOP 10 데이터를 불러오지 못했습니다. Actions 로그의 [네이버] 줄을 확인하세요.")
        sys.exit(1)

    send(build_message(themes, top10, now))


if __name__ == "__main__":
    main()
