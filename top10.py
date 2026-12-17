"""KRX 상승률 TOP10 알림 (유가증권+코스닥, 직전 거래일 정규장 기준) + 섹터/테마"""
import html
import os
import sys
import time

import pandas as pd
import requests

from main import find_trading_days, fetch_krx, title_with_basis, sent_line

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


def short_code(code):
    code = str(code).strip()
    # ISIN(KR7...) 12자리면 6자리 단축코드만 추출
    return code[3:9] if len(code) == 12 else code.zfill(6)


def pick(row, *keys):
    for key in keys:
        if row.get(key) not in (None, ""):
            return str(row[key])
    return ""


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


def link(url, code, label):
    return f'<a href="{url.format(code=code)}">{html.escape(label)}</a>'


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


def split_messages(header, blocks):
    """종목 단위로 나눠 텔레그램 길이 제한을 넘지 않게 합니다."""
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


def build_messages(df, ymd):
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
    for message in build_messages(pd.concat(frames, ignore_index=True), ymd):
        send(message)


if __name__ == "__main__":
    main()
