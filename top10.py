"""KRX 상승률 TOP10(섹터·테마 표시) + 네이버 테마·대장주 & 거래대금 TOP 10 알림

1) 🚀 KRX 상승률 TOP10  : 직전 거래일 정규장 기준 (KRX Open API)
2) 📊 테마·대장주 & 거래대금 TOP 10 : 실행 시점 기준 (네이버 증권 비공식 API)
※ main.py의 KRX 유틸리티(find_trading_days 등)를 import 합니다.
"""
import datetime as dt
import html
import os
import re
import sys
import time
from math import log10

import pandas as pd
import requests

from main import find_trading_days, fetch_krx, title_with_basis, sent_line

KST = dt.timezone(dt.timedelta(hours=9))

# 네이버 증권 주소 ({code} 자리에 6자리 종목코드가 들어갑니다)
NAVER = "https://stock.naver.com/domestic/stock/{code}"
NEWS_URL = NAVER + "/news"      # 종목명, 뉴스
CHART_URL = NAVER + "/price"    # 차트·시세
NOTICE_URL = ""                 # 공시 탭 주소를 넣으면 '공시' 링크가 생깁니다

# 네이버 증권 업종/테마 조회 (비공식 API라 예고 없이 바뀔 수 있습니다)
API = "https://stock.naver.com/api"
HEADERS = {"User-Agent": "Mozilla/5.0",
           "Referer": "https://stock.naver.com/",
           "Accept": "application/json"}
CATEGORIES = [("sector", "industries", "upjong"),   # 섹터(업종)
              ("theme", "themes", "theme")]         # 테마
REQUEST_GAP = 0.15              # 요청 간격(초)
TELEGRAM_LIMIT = 3800           # 메시지 1건 최대 길이 (텔레그램 한도 4096)

THEME_COUNT = 10                # 보낼 테마 수
STOCK_COUNT = 3                 # 테마별 대장주 수
TOP10_COUNT = 10                # 거래대금 TOP 종목 수
THEME_TITLE = "실시간 테마 대장주"  # 테마 목록 위에 붙는 제목


# ─────────── 공통 ───────────
def short_code(code):
    code = str(code).strip()
    # ISIN(KR7...) 12자리면 6자리 단축코드만 추출
    return code[3:9] if len(code) == 12 else code.zfill(6)


def pick(row, *keys):
    for key in keys:
        if row.get(key) not in (None, ""):
            return str(row[key])
    return ""


def link(url, code, label):
    return f'<a href="{url.format(code=code)}">{html.escape(label)}</a>'


def split_messages(header, blocks):
    """블록 단위로 나눠 텔레그램 길이 제한을 넘지 않게 합니다."""
    messages, current = [], header
    for block in blocks:
        if len(current) + len(block) + 2 > TELEGRAM_LIMIT:
            messages.append(current)
            current = block
        else:
            current += "\n\n" + block
    return messages + [current]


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
    time.sleep(0.5)


# ─────────── 1. KRX 상승률 TOP10 + 섹터·테마 ───────────
def fetch_all(session, path, params):
    """cursor를 따라가며 목록 전체를 가져옵니다."""
    rows, cursor, seen = [], None, set()
    while True:
        query = dict(params, cursor=cursor) if cursor else params
        time.sleep(REQUEST_GAP)
        r = session.get(API + path, params=query, timeout=20)
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list):
            return rows + data
        page = data.get("items", data.get("content"))
        if page is None:
            raise ValueError(f"응답 형식 변경: {path} / 키={list(data)}")
        rows += page
        cursor = data.get("cursor")
        if not data.get("hasNext") or not cursor or cursor in seen:
            return rows
        seen.add(cursor)


def fetch_tags(codes):
    """대상 종목이 속한 업종·테마를 전부 찾습니다."""
    tags = {c: {"sector": [], "theme": []} for c in codes}
    failed = set()
    session = requests.Session()
    session.headers.update(HEADERS)

    for kind, rank_name, detail_name in CATEGORIES:
        try:
            groups = fetch_all(session, f"/stockSecurity/rankings/v2/domestic/{rank_name}",
                               {"sortType": "changeRate", "period": "daily", "size": 100})
            if not groups:
                raise ValueError("목록이 비어 있음")
        except Exception as e:
            print(f"{rank_name} 목록 실패: {e}", file=sys.stderr)
            failed.add(kind)
            continue

        errors = 0
        for g in groups:
            no = pick(g, "no", "code", "themeCode", "industryCode", "upjongCode")
            name = pick(g, "name", "themeName", "industryName", "upjongName")
            if not no or not name:
                print(f"{rank_name} 항목 형식 확인 필요: 키={list(g)}", file=sys.stderr)
                failed.add(kind)
                break
            try:
                stocks = fetch_all(session, f"/domestic/market/{detail_name}/{no}/stocklist",
                                   {"sortType": "marketCap", "sortDirection": "desc", "size": 100})
                for s in stocks:
                    code = pick(s, "itemcode", "itemCode", "stockCode", "code").upper()
                    if not code:
                        raise ValueError(f"종목코드 없음: 키={list(s)}")
                    if code in tags and name not in tags[code][kind]:
                        tags[code][kind].append(name)
                errors = 0
            except Exception as e:
                print(f"{name} 구성종목 실패: {e}", file=sys.stderr)
                failed.add(kind)
                errors += 1
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status in (403, 429) or errors >= 5:
                    break  # 차단 또는 연속 실패 시 중단
    return tags, failed


def tag_text(names, failed):
    if names:
        text = html.escape(", ".join(names))
        return text + " (일부 누락 가능)" if failed else text
    return "조회 실패" if failed else "없음"


def stock_line(i, r, tags, failed):
    code = short_code(r.code)
    links = [link(NEWS_URL, code, "뉴스"), link(CHART_URL, code, "차트")]
    if NOTICE_URL:
        links.append(link(NOTICE_URL, code, "공시"))
    t = tags.get(code, {"sector": [], "theme": []})
    return (f"{i}) {link(NEWS_URL, code, r.name)} ({r.rate:.2f}% / {r.value:,.0f}억)\n"
            f"     🏭 섹터: {tag_text(t['sector'], 'sector' in failed)}\n"
            f"     🏷 테마: {tag_text(t['theme'], 'theme' in failed)}\n"
            f"     └ {' | '.join(links)}")


def build_krx_messages(df, ymd):
    # 가격제한폭(±30%) 초과 종목(신규상장, 정리매매 등)은 제외
    top = (df[(df["volume"] > 0) & (df["rate"] <= 30.5)]
           .sort_values(["rate", "value"], ascending=False)
           .head(10))
    tags, failed = fetch_tags([short_code(c) for c in top["code"]])
    blocks = [stock_line(i, r, tags, failed) for i, r in enumerate(top.itertuples(), 1)]
    header = (title_with_basis("🚀 [KRX 상승률 TOP10]", ymd) + "\n"
              "- 거래소: KRX / 시간: 정규장\n"
              + sent_line(ymd))
    return split_messages(header, blocks)


def run_krx():
    days = find_trading_days(1)
    if not days:
        send("⚠️ KRX 데이터를 불러오지 못했습니다. KRX_API_KEY를 확인하세요.")
        return False
    ymd = days[0]
    frames = [fetch_krx(m, ymd) for m in ("유가증권", "코스닥")]
    if any(f.empty for f in frames):
        send("⚠️ 유가증권/코스닥 중 일부 데이터를 불러오지 못했습니다.")
        return False
    for message in build_krx_messages(pd.concat(frames, ignore_index=True), ymd):
        send(message)
    return True


# ─────────── 2. 테마·대장주 & 거래대금 TOP 10 (네이버 증권) ───────────
def get_items(path, params):
    for attempt in range(3):
        try:
            r = requests.get(API + path, params=params, headers=HEADERS, timeout=20)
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


def pick_any(d, *keys):
    """응답 필드 이름이 다를 수 있어 후보를 차례로 찾는다(대소문자 무시, price·krx 하위 포함)"""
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
    return num(pick_any(d, "changeRate", "prevChangeRate", "fluctuationsRatio", "fluctuationRate"))


def _log(x):
    return log10(max(x, 1e-9))


def value_eok(d):
    """거래대금(억원). 단위(원/천원/백만원/억원)는 현재가×거래량과 비교해 판별"""
    raw = num(pick_any(d, "tradingValue", "accumulatedTradingValue", "accAmount",
                       "accumulatedTradingAmount", "tradeAmount"))
    if raw is None:
        return None
    price = num(pick_any(d, "nowPrice", "currentPrice", "closePrice", "tradePrice"))
    volume = num(pick_any(d, "tradingVolume", "accumulatedTradingVolume", "accQuant", "tradeVolume"))
    scale = 1.0
    if raw and price and volume:
        ratio = price * volume / raw
        scale = min((1.0, 1e3, 1e6, 1e8), key=lambda s: abs(_log(ratio) - _log(s)))
    return raw * scale / 1e8


def parse_stock(d):
    code = str(pick_any(d, "itemCode", "stockCode", "code") or "")
    name = pick_any(d, "itemName", "stockName", "name")
    rate = change_rate(d)
    if not code or not name or rate is None:
        return None
    return {"code": code[-6:], "name": str(name), "rate": rate, "value": value_eok(d)}


def fetch_themes():
    ranking = get_items("/stockSecurity/rankings/v2/domestic/themes",
                        {"sortType": "changeRate", "size": 50, "period": "daily"})
    result = []
    for t in ranking:
        no = pick_any(t, "no", "code", "themeCode", "themeNo")
        name = pick_any(t, "name", "themeName", "title")
        if no is None or name is None:
            print(f"[네이버] 테마 필드 확인 필요: {t}", file=sys.stderr)
            continue
        rows = get_items(f"/domestic/market/theme/{no}/stocklist",
                         {"sortType": "changeRate", "sortDirection": "desc", "size": 100})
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

    if not candidates:  # 순위 API가 안 될 때: 상위 테마 구성종목에서 거래대금 상위를 모읍니다
        ranking = get_items("/stockSecurity/rankings/v2/domestic/themes",
                            {"sortType": "changeRate", "size": 15, "period": "daily"})
        seen = {}
        for t in ranking:
            no = pick_any(t, "no", "code", "themeCode", "themeNo")
            if no is None:
                continue
            rows = get_items(f"/domestic/market/theme/{no}/stocklist",
                             {"sortType": "tradingValue", "sortDirection": "desc", "size": 30})
            for s in map(parse_stock, rows):
                if s and s["value"] is not None:
                    prev = seen.get(s["code"])
                    if prev is None or s["value"] > prev["value"]:
                        seen[s["code"]] = s
            time.sleep(0.2)
        candidates = list(seen.values())

    candidates.sort(key=lambda s: s["value"], reverse=True)
    return candidates[:TOP10_COUNT]


def build_naver_messages(themes, top10, now):
    slot_label = "오전 정규장" if now.hour < 12 else "장 마감 후"
    header = (f"📊 <b>테마·대장주 &amp; 거래대금 TOP 10</b> ({slot_label})\n"
              f"{now:%Y-%m-%d %H:%M} KST 기준 · 누적 거래대금")
    blocks = []
    if top10:
        lines = [f"💰 <b>거래대금 상위 TOP {len(top10)}</b>"]
        for idx, s in enumerate(top10, 1):
            code = s["code"]
            lines.append(f"{idx}. {link(CHART_URL, code, s['name'])} | "
                         f"{s['rate']:+.2f}% | {s['value']:,.1f}억 원")
        blocks.append("\n".join(lines))
    for i, t in enumerate(themes, 1):
        lines = [f"<b>{i}. {html.escape(t['name'])} | {t['rate']:+.2f}%</b>"]
        for s in t["stocks"]:
            code = s["code"]
            value = "-" if s["value"] is None else f"{s['value']:,.1f}억 원"
            lines.append(f"- {link(CHART_URL, code, s['name'])} | {s['rate']:+.2f}% | {value} | "
                         f"{link(NEWS_URL, code, '뉴스')}")
        if i == 1:  # 첫 테마 위에 제목을 붙입니다 (메시지가 나뉘어도 제목만 따로 남지 않게)
            lines.insert(0, f"🔥 <b>{THEME_TITLE}</b>")
        blocks.append("\n".join(lines))
    return split_messages(header, blocks)


def run_naver():
    themes = fetch_themes()
    top10 = fetch_top10()
    if not themes and not top10:
        send("⚠️ 테마 및 TOP 10 데이터를 불러오지 못했습니다. Actions 로그의 [네이버] 줄을 확인하세요.")
        return False
    for message in build_naver_messages(themes, top10, dt.datetime.now(KST)):
        send(message)
    return True


def main():
    results = [run_krx(), run_naver()]   # 한쪽이 실패해도 다른 쪽은 발송
    if not all(results):
        sys.exit(1)


if __name__ == "__main__":
    main()
