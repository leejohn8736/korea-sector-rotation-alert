"""예상 섹터 테마 리포트 (KRX Open API 기반 + Groq AI 요약)

실행: python main.py KR US   (KR만 지원, US 인자는 무시)
- top10.py가 이 파일의 KRX 유틸리티(fetch_krx 등)를 import 하므로 함수명을 바꾸지 마세요.
- 테마 분류는 아래 THEMES(종목명 키워드/정확한 종목명)로 합니다. 종목이 엉뚱한 테마에 들어가면 THEMES만 고치세요.
"""
import datetime as dt
import json
import os
import re
import sys
import time
from functools import lru_cache

import pandas as pd
import requests

KST = dt.timezone(dt.timedelta(hours=9))

KRX_BASE = "https://data-dbg.krx.co.kr/svc/apis"
KRX_ENDPOINTS = {
    "유가증권": f"{KRX_BASE}/sto/stk_bydd_trd",
    "코스닥": f"{KRX_BASE}/sto/ksq_bydd_trd",
    "ETF": f"{KRX_BASE}/etp/etf_bydd_trd",
}
COLS = ["market", "code", "name", "close", "rate", "volume", "value"]

DATA_DIR = "docs/data"
LINE = "━" * 14
TELEGRAM_LIMIT = 3900
MIN_STOCK_VALUE = 100        # 상승·하락률 TOP 최소 거래대금(억)
SURGE_MIN_VALUE = 50         # 거래대금 급증 최소 금액(억)
SURGE_MIN_PREV = 5           # 급증 계산용 전일 최소 거래대금(억)
RATE_LIMIT = 30.5            # 가격제한폭 초과(신규상장 등) 제외

# ─────────── 테마 분류 (순서 = 키워드 매칭 우선순위) ───────────
# (테마명, [종목명에 포함되면 해당 테마인 키워드], [정확히 일치하는 종목명])
THEMES = [
    ("반도체",
     ["반도체", "하이닉스", "삼성전자", "리노공업", "이오테크닉스", "원익IPS", "원익QnC", "피에스케이", "이수페타시스",
      "DB하이텍", "솔브레인", "동진쎄미켐", "티씨케이", "한솔케미칼", "두산테스나", "네패스", "유진테크", "에프에스티",
      "주성엔지니어링", "HPSP", "테크윙", "하나마이크론", "가온칩스", "제주반도체"],
     ["ISC", "테스", "파크시스템스", "코미코", "심텍"]),
    ("2차전지",
     ["2차전지", "이차전지", "배터리", "에코프로", "엘앤에프", "삼성SDI", "LG에너지솔루션", "SK이노베이션", "포스코퓨처엠",
      "SK아이이테크놀로지", "대주전자재료", "천보", "솔루스첨단소재", "코스모신소재", "엔켐", "더블유씨피", "피엔티",
      "리튬", "양극재", "음극재", "롯데에너지머티리얼즈", "일진머티리얼즈"],
     ["SKC"]),
    ("AI·로봇",
     ["로봇", "로보틱스", "AI", "인공지능", "에이아이", "뉴로메카"],
     []),
    ("방산·우주",
     ["항공", "에어로", "한화시스템", "LIG넥스원", "현대로템", "풍산", "빅텍", "스페이스", "우주", "위성", "쎄트렉",
      "인텔리안", "컨텍", "휴니드", "퍼스텍", "방산", "국방"],
     []),
    ("조선·해운",
     ["조선", "해운", "HMM", "팬오션", "마린", "선박", "삼강엠앤티", "한국카본", "STX"],
     ["삼성중공업", "HD현대중공업", "한화오션", "HD현대미포", "HD한국조선해양"]),
    ("전력·원전",
     ["전력", "전선", "일렉트릭", "ELECTRIC", "원전", "원자력", "변압기", "한전", "제룡", "산일", "일진전기"],
     ["두산에너빌리티", "효성중공업", "LS", "LS에코에너지", "LS머트리얼즈"]),
    ("자동차·부품",
     ["자동차", "오토", "모비스", "만도", "현대위아", "에스엘", "성우하이텍", "화승", "서연이화", "명신산업", "한온시스템",
      "한국타이어", "넥센타이어", "금호타이어", "기아", "현대차2우", "현대차3우", "대원강업", "상신브레이크", "동양피스톤"],
     ["현대차", "현대차우", "KG모빌리티"]),
    ("엔터·게임",
     ["엔터", "게임", "하이브", "JYP", "에스엠", "와이지엔터", "스튜디오", "콘텐트리", "콘텐츠", "엔씨소프트", "크래프톤",
      "넷마블", "펄어비스", "컴투스", "위메이드", "웹젠", "데브시스터즈", "네오위즈", "디어유"],
     ["SM", "CJ ENM", "YG PLUS", "카카오게임즈"]),
    ("플랫폼·SW",
     ["플랫폼", "카카오", "NAVER", "네이버", "소프트웨어", "더존비즈온", "한글과컴퓨터", "웹케시", "알서포트", "다우기술"],
     []),
    ("바이오·제약",
     ["바이오", "제약", "약품", "파마", "메디", "헬스", "의료", "진단", "셀트리온", "알테오젠", "유한양행", "종근당", "대웅",
      "휴젤", "클래시스", "오스코텍", "펩트론", "씨젠", "휴온스", "에스티팜"],
     []),
    ("금융·증권",
     ["금융", "증권", "은행", "보험", "생명", "손해", "캐피탈", "벤처투자", "자산운용", "미래에셋"],
     ["신한지주", "KB금융", "삼성화재", "DB손해보험", "기업은행"]),
    ("철강·소재",
     ["철강", "제철", "스틸", "철관", "강관", "신소재", "메탈", "금속", "케미칼", "화학", "POSCO", "포스코", "고려아연", "세아"],
     ["LG화학"]),
    ("건설·인프라",
     ["건설", "건축", "인프라", "시멘트", "레미콘", "산업개발", "이앤씨", "E&C", "삼성E&A", "삼성물산", "토목"],
     []),
    ("신재생·에너지",
     ["태양광", "풍력", "수소", "신재생", "솔라", "연료전지", "에너지", "OCI", "한화솔루션", "씨에스윈드", "두산퓨얼셀"],
     ["HD현대에너지솔루션"]),
]


def norm(s):
    return re.sub(r"[\s.\-]", "", str(s)).upper()


_EXACT = {norm(n): t for t, _, names in THEMES for n in names}
_KEYWORDS = [(t, [norm(k) for k in kws]) for t, kws, _ in THEMES]


@lru_cache(maxsize=None)
def classify(name):
    n = norm(name)
    if n in _EXACT:                       # 1순위: 정확한 종목명
        return _EXACT[n]
    for theme, kws in _KEYWORDS:          # 2순위: 키워드(THEMES 순서대로)
        if any(k in n for k in kws):
            return theme
    return None


# ─────────── KRX 공통 유틸리티 (top10.py 호환용 — 수정 금지) ───────────
def fmt_eok(v):
    return f"{v / 10000:.1f}조" if abs(v) >= 10000 else f"{v:,.0f}억"


def to_num(s):
    return pd.to_numeric(s.astype(str).str.replace(",", "", regex=False), errors="coerce")


def fetch_krx(market, ymd):
    key = os.environ.get("KRX_API_KEY", "")
    try:
        r = requests.get(
            KRX_ENDPOINTS[market],
            headers={"AUTH_KEY": key},
            params={"basDd": ymd},
            timeout=30,
        )
        r.raise_for_status()
        rows = r.json().get("OutBlock_1", [])
    except Exception as e:
        print(f"[KRX] {market} {ymd} 실패: {e}", file=sys.stderr)
        return pd.DataFrame()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    out = pd.DataFrame({
        "market": market,
        "code": df.get("ISU_CD"),
        "name": df.get("ISU_NM"),
        "close": to_num(df.get("TDD_CLSPRC")),
        "rate": to_num(df.get("FLUC_RT")),
        "volume": to_num(df.get("ACC_TRDVOL")),
        "value": to_num(df.get("ACC_TRDVAL")) / 1e8,
    })
    return out.dropna(subset=["name", "value"])


def find_trading_days(n=2):
    found, d = [], dt.datetime.now(KST).date()
    for _ in range(20):
        if d.weekday() < 5:
            ymd = d.strftime("%Y%m%d")
            if not fetch_krx("유가증권", ymd).empty:
                found.append(ymd)
                if len(found) == n:
                    break
        d -= dt.timedelta(days=1)
    return found


def title_with_basis(title, ymd):
    return f"{title} (기준 {ymd[:4]}-{ymd[4:6]}-{ymd[6:]} 15:30)"


def sent_line(ymd):
    now = dt.datetime.now(KST)
    line = f"⏰ 발송 {now:%Y-%m-%d %H:%M} (KST)"
    expected = now.date() - dt.timedelta(days=1)
    while expected.weekday() >= 5:
        expected -= dt.timedelta(days=1)
    if ymd < expected.strftime("%Y%m%d"):
        line += f"\n⚠️ {expected:%m-%d} 데이터 없음 (휴장 또는 KRX 갱신 전)"
    return line


# ─────────── 데이터 가공 ───────────
def load_day(ymd):
    out = {}
    for m in ("유가증권", "코스닥", "ETF"):
        df = fetch_krx(m, ymd) if ymd else pd.DataFrame()
        if df.empty:
            df = pd.DataFrame(columns=COLS)
        for c in ("rate", "volume", "value"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        out[m] = df.dropna(subset=["rate", "value"])
        out[m] = out[m][out[m]["volume"] > 0]
    return out


def stocks_of(day):
    return pd.concat([day["유가증권"], day["코스닥"]], ignore_index=True)


def theme_table(df):
    """테마별 거래대금 합계, 거래대금 가중 등락률, 종목 수, 종목 목록(거래대금순)"""
    if df.empty:
        return {}
    d = df.assign(theme=df["name"].map(classify)).dropna(subset=["theme"])
    out = {}
    for theme, g in d.groupby("theme"):
        v = float(g["value"].sum())
        if v <= 0:
            continue
        g = g.sort_values("value", ascending=False)
        out[theme] = {"name": theme, "value": v, "n": len(g),
                      "rate": float((g["rate"] * g["value"]).sum() / v),
                      "stocks": [(r.name, float(r.value), float(r.rate)) for r in g.itertuples()]}
    return out


def ranks(tbl):
    return {n: i for i, n in enumerate(sorted(tbl, key=lambda k: -tbl[k]["value"]), 1)}


def market_line(df, market):
    d = df[df["market"] == market]
    if d.empty:
        return None
    icon = "🏢" if market == "유가증권" else "🚀"
    up, dn = int((d["rate"] > 0).sum()), int((d["rate"] < 0).sum())
    return (f"{icon} {market}  거래대금 {fmt_eok(d['value'].sum())} · "
            f"🔺{up} 🔻{dn} ➖{len(d) - up - dn} · 평균 {d['rate'].mean():+.2f}%")


# ─────────── 문구 도우미 ───────────
NUMS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def num(i):
    return NUMS[i - 1] if i <= 10 else f"{i}."


def sgn(v):
    return f"{'+' if v >= 0 else '-'}{fmt_eok(abs(v))}"


def block(title, lines):
    return "\n".join([title, LINE] + (lines or ["▫️ 데이터 없음"]))


def bullets(lines):
    return [f"▫️ {x}" for x in lines]


def leaders(stocks, n):
    return " · ".join(f"{nm} {fmt_eok(v)}({r:+.1f}%)" for nm, v, r in stocks[:n])


def arrow(rank, prank):
    d = prank - rank
    return f"🔺{d}" if d > 0 else (f"🔻{-d}" if d < 0 else "➖")


# ─────────── AI 요약 (Groq) ───────────
def parse_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None


def call_groq(facts):
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return None
    models = [os.environ.get("GROQ_MODEL"), "openai/gpt-oss-120b", "openai/gpt-oss-20b"]
    system = ("너는 한국 주식시장 리포트 작성자다. 제공된 데이터의 수치와 이름만 사용하고 없는 수치·종목·뉴스는 만들지 마라. "
              "매수·매도 권유 표현은 쓰지 말고 관찰과 가능성 위주로 쓴다. 한 줄은 70자 이내. "
              "반드시 JSON 객체 하나만 출력한다(설명·코드블록 금지). 키: "
              "summary(6개 문자열 배열), expected(다음 거래일 예상 테마 3~4개), rotation(순환 섹터 예상 3개), wrap(정리 요약 3개).")
    for model in dict.fromkeys(m for m in models if m):
        try:
            r = requests.post("https://api.groq.com/openai/v1/chat/completions",
                              headers={"Authorization": f"Bearer {key}"},
                              json={"model": model, "temperature": 0.3, "max_tokens": 4000,
                                    "messages": [{"role": "system", "content": system},
                                                 {"role": "user", "content": facts}]},
                              timeout=90)
            if r.status_code in (400, 404):
                print(f"[Groq] {model} 사용 불가: {r.text[:200]}", file=sys.stderr)
                continue
            r.raise_for_status()
            data = parse_json(r.json()["choices"][0]["message"].get("content"))
            if data:
                return data
            print(f"[Groq] {model} JSON 파싱 실패", file=sys.stderr)
        except Exception as e:
            print(f"[Groq] {model} 실패: {e}", file=sys.stderr)
            time.sleep(2)
    return None


def ai_lines(data, key, min_n, max_n):
    items = data.get(key) if data else None
    items = [str(x).strip() for x in items if str(x).strip()] if isinstance(items, list) else []
    return items[:max_n] if len(items) >= min_n else None


# ─────────── 발송 ───────────
def pack(sections, limit=TELEGRAM_LIMIT - 30):
    msgs, cur = [], ""
    for sec in (s.strip("\n") for s in sections if s and s.strip()):
        if len(sec) > limit:
            if cur:
                msgs.append(cur)
            cur = ""
            for ln in sec.split("\n"):
                if cur and len(cur) + len(ln) + 1 > limit:
                    msgs.append(cur)
                    cur = ""
                cur = f"{cur}\n{ln}" if cur else ln
        elif cur and len(cur) + len(sec) + 2 > limit:
            msgs.append(cur)
            cur = sec
        else:
            cur = f"{cur}\n\n{sec}" if cur else sec
    return msgs + ([cur] if cur else [])


def send(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print(text)
        return
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
                      timeout=20)
    if not r.ok:
        print("텔레그램 실패:", r.text, file=sys.stderr)
        sys.exit(1)
    time.sleep(0.5)


def send_all(header, sections):
    """모든 발송 메시지 맨 위에 header(제목·기준일·발송시간)를 붙여 보낸다.
    header 길이만큼 본문 한도를 줄여서 텔레그램 글자 제한을 넘지 않게 한다."""
    limit = TELEGRAM_LIMIT - 30 - len(header) - 30
    messages = pack(sections, limit=limit)
    n = len(messages)
    for i, m in enumerate(messages, 1):
        head = f"{header}\n📨 ({i}/{n})" if n > 1 else header
        send(f"{head}\n\n{m}")
    return messages


def save_report(ymd, payload):
    os.makedirs(DATA_DIR, exist_ok=True)
    for name in ("latest.json", f"report-{ymd}.json"):
        with open(f"{DATA_DIR}/{name}", "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1, default=str)


# ─────────── 메인 ───────────
def main(argv):
    args = {a.upper() for a in argv}
    if args and "KR" not in args:
        print("KR 인자가 없어 실행하지 않습니다. (US는 지원하지 않습니다)")
        return
    if "US" in args:
        print("[안내] US는 지원하지 않아 KR만 실행합니다.", file=sys.stderr)

    days = find_trading_days(2)
    if not days:
        send("⚠️ KRX 데이터를 불러오지 못했습니다. KRX_API_KEY를 확인하세요.")
        sys.exit(1)
    ymd, pymd = days[0], (days[1] if len(days) > 1 else None)
    today, prev = load_day(ymd), load_day(pymd)
    if today["유가증권"].empty or today["코스닥"].empty:
        send("⚠️ 유가증권/코스닥 중 일부 데이터를 불러오지 못했습니다.")
        sys.exit(1)

    raw, praw = stocks_of(today), stocks_of(prev)
    tt, pt = theme_table(raw), theme_table(praw)
    tr, pr = ranks(tt), ranks(pt)
    by_value = sorted(tt.values(), key=lambda t: -t["value"])
    mlines = [l for l in (market_line(raw, "유가증권"), market_line(raw, "코스닥")) if l]

    # 거래대금 유입·이탈 (전일 대비)
    diffs = [(tt[n], tt[n]["value"] - pt[n]["value"], pt[n]["value"]) for n in tt if n in pt]
    inflow = sorted((x for x in diffs if x[1] > 0), key=lambda x: -x[1])[:6]
    outflow = sorted((x for x in diffs if x[1] < 0), key=lambda x: x[1])[:6]

    # ── 1. AI 요약 / 대체 문구 ──
    facts = "\n".join(
        [f"기준일 {ymd}"] + mlines +
        ["테마(거래대금/가중등락률/종목수): " + "; ".join(
            f"{t['name']} {fmt_eok(t['value'])} {t['rate']:+.2f}% {t['n']}종목" for t in by_value[:10])] +
        ["유입: " + ", ".join(f"{t['name']} {sgn(d)}" for t, d, _ in inflow)] +
        ["이탈: " + ", ".join(f"{t['name']} {sgn(d)}" for t, d, _ in outflow)])
    ai = call_groq(facts)
    summary = ai_lines(ai, "summary", 3, 6)
    if not summary:
        summary = ["AI 요약 연결 지연 또는 모델 오류 → 데이터 기반 대체 문구입니다"] + mlines

    # 모든 발송 메시지(1/N, 2/N, ...) 맨 위에 공통으로 붙는 제목·기준일·발송시간
    header = title_with_basis("📊 예상 섹터 테마 리포트", ymd) + "\n" + sent_line(ymd)

    # ── 3. 테마 순위 ──
    rank_lines = []
    for i, t in enumerate(by_value[:12], 1):
        change = (f"{pr[t['name']]}위→{i}위 {arrow(i, pr[t['name']])}" if t["name"] in pr else f"신규→{i}위 🆕")
        rank_lines.append(f"{num(i)} {t['name']}  {fmt_eok(t['value'])} · {t['rate']:+.2f}% · {t['n']}종목 · {change}")

    # ── 4. 테마별 거래대금 종목정리 ──
    detail = []
    for i, t in enumerate(by_value[:10], 1):
        detail.append(f"{num(i)} {t['name']}  {fmt_eok(t['value'])} · {t['rate']:+.2f}%\n   └ {leaders(t['stocks'], 5)}")

    # ── 5·6. 시장별 테마·섹터 정리 ──
    def market_block(market, icon, limit):
        tbl = theme_table(raw[raw["market"] == market])
        rows = sorted(tbl.values(), key=lambda t: -t["value"])[:limit]
        lines = [f"{num(i)} {t['name']}: 거래대금 {fmt_eok(t['value'])}, 평균 {t['rate']:+.2f}%, 대장 {leaders(t['stocks'], 3)}"
                 for i, t in enumerate(rows, 1)]
        return block(f"{icon} {market} 테마·섹터 정리 ({limit})", lines)

    # ── 거래대금 유입·이탈 ──
    def flow_lines(items):
        return [f"{num(i)} {t['name']}  {sgn(d)} ({fmt_eok(pv)} → {fmt_eok(t['value'])})"
                for i, (t, d, pv) in enumerate(items, 1)] or ["▫️ 해당 없음"]

    # ── 시장별 종목 TOP ──
    def top_value(df, limit=10):
        d = df.sort_values("value", ascending=False).head(limit)
        return [f"{num(i)} {r.name}  {fmt_eok(r.value)} · {r.rate:+.2f}%" for i, r in enumerate(d.itertuples(), 1)]

    liquid = raw[(raw["value"] >= MIN_STOCK_VALUE) & (raw["rate"].abs() <= RATE_LIMIT)]

    def rate_lines(d):
        return [f"{num(i)} {r.name}  {r.rate:+.2f}% · {fmt_eok(r.value)} ({r.market})" for i, r in enumerate(d.itertuples(), 1)]

    surge = []
    if not praw.empty:
        pv = praw.drop_duplicates("code").set_index("code")["value"]
        s = raw.assign(prev=raw["code"].map(pv))
        s = s[(s["value"] >= SURGE_MIN_VALUE) & (s["prev"] >= SURGE_MIN_PREV)]
        s = s.assign(ratio=s["value"] / s["prev"]).sort_values("ratio", ascending=False).head(10)
        surge = [f"{num(i)} {r.name}  x{r.ratio:.1f}배 ({fmt_eok(r.prev)} → {fmt_eok(r.value)}) · {r.rate:+.2f}%"
                 for i, r in enumerate(s.itertuples(), 1)]

    # ── 전일 테마 리뷰 ──
    review = []
    for i, n in enumerate(sorted(pt, key=lambda k: -pt[k]["value"])[:3], 1):
        t = tt.get(n)
        now = (f"오늘 {tr[n]}위({fmt_eok(t['value'])}, 평균 {t['rate']:+.2f}%)" if t else "오늘 데이터 없음")
        review.append(f"{num(i)} {n}: 어제 {pr[n]}위({fmt_eok(pt[n]['value'])}) → {now}")

    # ── 예상 테마 / 순환 섹터 / 정리 요약 ──
    fb_expected = []
    if inflow:
        fb_expected = [", ".join(t["name"] for t, _, _ in inflow[:3])] + [
            f"{t['name']}: 거래대금 {sgn(d)} 유입 ({fmt_eok(pv)} → {fmt_eok(t['value'])})" for t, d, pv in inflow[:3]]
    fb_rotation = [f"{o['name']} → {i['name']}: {o['name']} 거래대금 {fmt_eok(abs(od))} 감소, {i['name']} {fmt_eok(idl)} 증가"
                   for (o, od, _), (i, idl, _) in zip(outflow, inflow)][:3]
    fb_wrap = ([f"거래대금 1위 테마는 {by_value[0]['name']}({fmt_eok(by_value[0]['value'])})입니다."] if by_value else []) + mlines
    expected = ai_lines(ai, "expected", 3, 4) or fb_expected
    rotation = ai_lines(ai, "rotation", 3, 3) or fb_rotation
    wrap = ai_lines(ai, "wrap", 3, 3) or fb_wrap

    # header는 send_all()이 모든 메시지 맨 위에 붙이므로 여기서는 넣지 않는다
    sections = [
        block("📝 AI 섹터·테마 요약", bullets(summary)),
        block("🌐 시장 한눈에", bullets(mlines)),
        block("🔥 테마 순위 (거래대금순·전일 대비)", rank_lines),
        block("💰 테마별 거래대금 종목정리 TOP10", detail),
        market_block("유가증권", "🏢", 10),
        market_block("코스닥", "🚀", 5),
        block("📈 거래대금 유입 (순환 ↑)", flow_lines(inflow)),
        block("📉 거래대금 이탈 (순환 ↓)", flow_lines(outflow)),
        block("🏢 유가증권 거래대금 TOP", top_value(raw[raw["market"] == "유가증권"])),
        block("🚀 코스닥 거래대금 TOP", top_value(raw[raw["market"] == "코스닥"])),
        block("📦 ETF 거래대금 TOP", top_value(today["ETF"]) if not today["ETF"].empty else bullets(["데이터 없음"])),
        block("⚡ 상승률 TOP (거래대금 100억↑)", rate_lines(liquid.sort_values("rate", ascending=False).head(10))),
        block("🧊 하락률 TOP (거래대금 100억↑)", rate_lines(liquid.sort_values("rate").head(10))),
        block("💥 거래대금 급증 (전일 대비 배수)", surge),
        block("🔍 전일 테마 리뷰 (3)", review),
        block("🎯 다음 거래일 예상 테마", bullets(expected)),
        block("🔄 순환 섹터 예상", bullets(rotation)),
        block("✅ 정리 요약", bullets(wrap)),
    ]
    send_all(header, sections)

    save_report(ymd, {"basis": ymd, "prev_basis": pymd, "markets": mlines,
                      "themes": [{k: v for k, v in t.items() if k != "stocks"} for t in by_value],
                      "inflow": [(t["name"], d) for t, d, _ in inflow],
                      "outflow": [(t["name"], d) for t, d, _ in outflow],
                      "summary": summary, "expected": expected, "rotation": rotation, "wrap": wrap})


if __name__ == "__main__":
    main(sys.argv[1:])
