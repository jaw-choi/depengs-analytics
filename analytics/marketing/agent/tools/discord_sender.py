"""명시적으로 요청된 경우 분석 결과를 Discord 웹훅으로 전송합니다.

결과를 분야별 메시지 4개로 나눠, 분야마다 다른 채널(웹훅)로 보낼 수 있습니다.

    분야       .env 설정                    채널 예
    market     DISCORD_WEBHOOK_MARKET       #시장분석
    customer   DISCORD_WEBHOOK_CUSTOMER     #고객분석
    trends     DISCORD_WEBHOOK_TRENDS       #트렌드
    drafts     DISCORD_WEBHOOK_DRAFTS       #홍보초안

분야별 주소가 비어 있으면 DISCORD_WEBHOOK_URL로 보냅니다. 둘 다 없으면 아무것도 보내지 않고 오류를 냅니다.
"""
import os
from collections import defaultdict
from urllib.parse import urlsplit

from .common import http
from .s3_storage import market_namespace

LIMIT = 1900  # Discord 메시지 2,000자 제한보다 작게 분할
SECTIONS = ("market", "customer", "trends", "drafts")
WEBHOOK_ENV = {"market": "DISCORD_WEBHOOK_MARKET", "customer": "DISCORD_WEBHOOK_CUSTOMER",
               "trends": "DISCORD_WEBHOOK_TRENDS", "drafts": "DISCORD_WEBHOOK_DRAFTS"}
FALLBACK_ENV = "DISCORD_WEBHOOK_URL"
CHANNEL_TITLES = {"instagram": "Instagram", "x": "X", "steam": "Steam"}
LANGUAGE_NAMES = {"english": "영어", "koreana": "한국어", "schinese": "중국어 간체", "tchinese": "중국어 번체",
                  "japanese": "일본어"}
MAX_INSIGHTS = 12
MAX_EXCLUDED_PER_SOURCE = 15


def _header(title, doc):
    tag = "[DEMO] " if doc.get("demo") else ""
    return f"**{tag}Depengs GamePulse · {title}** ({doc['generated_at'][:16]} UTC, run {doc.get('run_id')})"


def _game_names(market):
    return {g["app_id"]: g.get("name", str(g["app_id"])) for g in market.get("metrics", {}).get("games", [])}


def format_market(market, language_reports=None):
    """경쟁작 리뷰 분석: 요약, 게임별 통계, 인사이트, 언어별 추천율 비교."""
    metrics = market.get("metrics", {})
    names = _game_names(market)
    lines = [_header("시장 분석 (Market Agent)", market), "", market.get("summary") or "-", "", "**게임별 통계**"]
    for row in metrics.get("statistics", []):
        hours = row.get("median_playtime_minutes")
        playtime = f", 플레이 시간 중앙값 약 {round(hours / 60)}시간" if isinstance(hours, (int, float)) else ""
        lines.append(f"- {names.get(row['app_id'], row['app_id'])}: 리뷰 {row['n']}건, 표본 추천율 {row['recommendation_pct']}%{playtime}")
    rule = [i for i in market.get("insights", []) if not i["insight_id"].startswith("mkt-hyp")]
    hypotheses = [i for i in market.get("insights", []) if i["insight_id"].startswith("mkt-hyp")]
    lines += ["", f"**리뷰에서 반복된 반응** ({len(rule)}개 중 {min(len(rule), MAX_INSIGHTS)}개)"]
    lines += [f"- {i['finding']}" for i in rule[:MAX_INSIGHTS]] or ["- 없음"]
    if hypotheses:
        lines += ["", "**시장 가설 (LLM, 검증 필요)**", *(f"- {i['finding']}" for i in hypotheses)]
    if language_reports:
        lines += ["", "**언어별 표본 추천율** (리뷰 수)"]
        for language, doc in language_reports.items():
            stats = doc.get("metrics", {}).get("statistics", [])
            cells = [f"{names.get(s['app_id'], s['app_id'])} {s['recommendation_pct']}% ({s['n']})" for s in stats]
            lines.append(f"- {LANGUAGE_NAMES.get(language, language)}: " + (" · ".join(cells) or "리뷰 없음"))
    lines += ["", "경쟁작 리뷰 분석은 자사 게임의 사실이 아니며, 홍보에서는 가설로만 씁니다."]
    return "\n".join(lines)


def format_customer(customer):
    """팀원 Customer Agent 결과: 요약, 홍보 근거로 쓸 수 있는 항목, 나머지 개수."""
    if not customer:
        return "**Depengs GamePulse · 고객 분석 (Customer Agent)**\n\n저장소에 Customer Agent 결과가 없습니다."
    insights = customer.get("insights", [])
    eligible = [i for i in insights if i.get("marketing_eligible")]
    lines = [_header("고객 분석 (Customer Agent)", customer), "", customer.get("summary") or "-", "",
             f"**홍보 근거로 쓸 수 있는 항목** ({len(eligible)}개)"]
    for i in eligible:
        size = next((e.get("value") for e in i.get("evidence", []) if e.get("type") == "sample_size"), None)
        lines.append(f"- {i['finding']}" + (f" [n={size}]" if size is not None and f"{size}건" not in i["finding"] else ""))
    if not eligible:
        lines.append("- 없음")
    others = defaultdict(int)
    for i in insights:
        if not i.get("marketing_eligible"):
            others[i.get("source_type", "other")] += 1
    if others:
        lines += ["", "**참고용 항목** (홍보 근거로 쓰지 않음): " + ", ".join(f"{k} {v}개" for k, v in sorted(others.items()))]
    if customer.get("limitations"):
        lines += ["", "**한계**", *(f"- {x}" for x in customer["limitations"][:5])]
    return "\n".join(lines)


def format_trends(marketing, trends=None):
    """트렌드: 선택된 키워드와 점수·뜻·근거, 그리고 제외된 후보 목록."""
    ranked = marketing.get("ranked_keywords", [])
    lines = [_header("트렌드", marketing), ""]
    if trends and marketing.get("inputs", {}).get("trends", {}).get("run_id") not in (None, trends.get("run_id")):
        trends = None   # 초안에 쓰인 수집 결과와 다르면 후보 목록을 섞지 않는다
        lines.append("(저장소의 최신 트렌드 수집이 이 초안 이후에 갱신되어 후보 목록은 생략합니다.)")
    if trends:
        metrics = trends.get("metrics", {})
        lines.append(f"수집 후보 {metrics.get('candidate_count', len(metrics.get('candidates', [])))}개 중 "
                     f"{len(ranked)}개 선택 (지역 {metrics.get('region', marketing.get('region'))}, "
                     f"수집 {trends['generated_at'][:16]} UTC)")
        if metrics.get("failed_collectors"):
            lines.append("수집 실패: " + ", ".join(map(str, metrics["failed_collectors"])))
    reviews = marketing.get("expression_review") or []
    if reviews:
        picked = sum(1 for r in reviews if r.get("selected"))
        lines += ["", f"**유행 표현 후보** (수집 {len(reviews)}개 중 {picked}개 사용 가능)"]
        for r in reviews:
            mark = "📌 지정" if r.get("preferred") else "✅ 사용 가능" if r.get("selected") else "❌ 제외"
            detail = (f"같은 말: {r['duplicate_of']}" if r.get("duplicate_of")
                      else f"활용도 {r.get('usable')}, 톤 {r.get('tone_fit')}" if r.get("usable") is not None else "평가 없음")
            lines.append(f"- **{r['keyword']}** {mark} (영상 {r.get('videos')}개, {detail})")
            if r.get("meaning"):
                lines.append(f"  뜻(LLM 풀이, 확인 필요): {r['meaning']}")
            if r.get("reason"):
                lines.append(f"  평가: {r['reason']}")
            if r.get("evidence_urls"):
                lines.append("  근거: " + " ".join(f"<{u}>" for u in r["evidence_urls"] if u))
        if len(reviews) < 3:
            lines.append(f"(이번 수집에서 나온 표현이 {len(reviews)}개뿐입니다.)")
    if marketing.get("required_expressions"):
        lines.append("초안에 반드시 쓴 표현: " + ", ".join(marketing["required_expressions"]))
    ranked = [k for k in ranked if k.get("source") != "youtube_expression"] if reviews else ranked
    lines += ["", "**선택된 트렌드 (영상 제목 등)**" if reviews else "**선택된 트렌드**"]
    for k in ranked:
        lines.append(f"- **{k['keyword']}** ({k['source']}, 점수 {k['score']})")
        if k.get("meaning"):
            lines.append(f"  뜻(LLM 풀이, 확인 필요): {k['meaning']}")
        if k.get("reason"):
            lines.append(f"  선택 이유: {k['reason']}")
        for ev in (k.get("evidence") or [])[:2]:
            lines.append(f"  근거: {ev.get('title', '')[:60]} <{ev.get('url')}>")
    if not ranked:
        lines.append("- 선택된 트렌드 없음 (초안은 일반 장르 해시태그만 사용)")
    if trends:
        chosen = {k["keyword"] for k in ranked}
        excluded = defaultdict(list)
        for c in trends.get("metrics", {}).get("candidates", []):
            if c["keyword"] not in chosen:
                excluded[c["source"]].append(c["keyword"])
        if excluded:
            lines += ["", "**제외된 후보** (관련성·안전성 기준 미달)"]
            for source, words in sorted(excluded.items()):
                more = f" 외 {len(words) - MAX_EXCLUDED_PER_SOURCE}개" if len(words) > MAX_EXCLUDED_PER_SOURCE else ""
                shown = [w[:40] for w in words[:MAX_EXCLUDED_PER_SOURCE]]
                lines.append(f"- {source} ({len(words)}): " + " / ".join(shown) + more)
    return "\n".join(lines)


def format_drafts(marketing):
    """홍보 초안: 타깃·메시지, 채널별 초안 전문, 인용한 근거, 검토 경고."""
    lines = [_header("홍보 초안", marketing), "검토 상태: 관리자 검토 필요 초안 (자동 게시 안 함)", "",
             f"- 타깃: {marketing['target_audience']['segment']}",
             f"- 메시지: {marketing['strategy']['message']}"]
    for channel, post in marketing["posts"].items():
        lines += ["", f"**[{CHANNEL_TITLES.get(channel, channel)} 초안]**", post["text"]]
        if post["hashtags"]:
            lines.append(" ".join(post["hashtags"]))
        if post.get("llm_slang"):
            lines.append("LLM이 추가한 유행어(수집 근거 없음, 확인 필요): " + ", ".join(post["llm_slang"]))
    lines += ["", "**사용한 인사이트**"]
    lines += [f"- {u['ref']} ({u['source_type']}, {u['usage']})" for u in marketing["used_insights"]] or ["- 없음"]
    if marketing.get("warnings"):
        lines += ["", "**검토 경고**", *(f"- {w}" for w in marketing["warnings"])]
    return "\n".join(lines)


def format_sections(market, marketing, customer=None, trends=None, language_reports=None):
    return {"market": format_market(market, language_reports), "customer": format_customer(customer),
            "trends": format_trends(marketing, trends), "drafts": format_drafts(marketing)}


def format_report(market, marketing, customer=None, trends=None, language_reports=None):
    """모든 분야를 한 메시지로 합친 리포트(미리보기·단일 채널용)."""
    return "\n\n".join(format_sections(market, marketing, customer, trends, language_reports).values())


# ---------- Discord 카드(embed) ----------
# 텍스트 리포트(format_*)는 미리보기·기록용으로 두고, 실제 전송은 읽기 쉬운 카드 형식으로 한다.
# 카드에는 사람이 볼 내용만 넣고 인사이트 ID 같은 추적 정보는 S3 결과 파일에 남긴다.
COLORS = {"market": 0x3B82F6, "language": 0x6366F1, "customer": 0x14B8A6, "trends": 0xF59E0B,
          "drafts": 0x22C55E, "instagram": 0xE1306C, "x": 0x111827, "steam": 0x1B2838, "warning": 0xEF4444}
FLAGS = {"english": "🇺🇸", "koreana": "🇰🇷", "schinese": "🇨🇳", "tchinese": "🇹🇼", "japanese": "🇯🇵"}
WARNING_TEXT = [
    (r"^Cached trends; verify age before publishing\.$", "이전에 수집한 트렌드를 다시 사용함"),
    (r"^Draft revision (\d+): (\d+) issue\(s\) -> (\d+)\.$", r"초안 자동 수정 \1회차: 문제 \2개 → \3개"),
    (r"^Expression candidates dropped by evidence check: (\d+)$", r"근거 확인에서 빠진 유행 표현 후보 \1개"),
    (r"^Preferred expression '(.+)' was not collected this run; not used\.$", r"지정 표현 '\1'이 이번 수집에 없어 사용하지 않음"),
    (r"^(\w+) draft is short \((\d+) < (\d+).*$", r"\1 초안 분량 부족 (\2자, 목표 \3자 이상)"),
    (r"^(\w+) draft does not say the game is upcoming.*$", r"\1 초안에 출시 예정 안내 없음"),
    (r"^x draft is about (\d+)/(\d+) weighted characters.*$", r"X 초안 글자 수 초과 (\1/\2)"),
    (r"^(\w+) draft contains gambling-like wording \((.+)\).*$", r"\1 초안에 사행성으로 읽힐 수 있는 표현: \2"),
    (r"^Only (\d+) usable expression\(s\) out of (\d+) collected.*$", r"쓸 만한 유행 표현이 수집 \2개 중 \1개뿐"),
]


def _cut(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _field(name, lines, inline=False):
    value = "\n".join(lines) if isinstance(lines, (list, tuple)) else str(lines)
    return {"name": _cut(name, 256), "value": _cut(value or "-", 1024), "inline": inline}


def _footer(doc):
    return {"text": _cut(f"{doc['generated_at'][:16].replace('T', ' ')} UTC · run {doc.get('run_id')}"
                         + (" · DEMO" if doc.get("demo") else ""), 2048)}


def _korean_warning(text):
    import re
    for pattern, replacement in WARNING_TEXT:
        if re.match(pattern, text):
            return re.sub(pattern, replacement, text)
    return text


MATCH_MARKS = {"match": "✅ 일치", "partial": "🟡 일부 일치", "mismatch": "❌ 불일치"}


def opportunity_embeds(market, names):
    """Playtime patterns, store-message vs review positioning, and LLM market hypotheses (no review IDs)."""
    metrics = market.get("metrics", {})
    fields = []
    playtime = [f"• **{names.get(r['app_id'], r['app_id'])}** {_cut(r['finding'], 220)}"
                for r in metrics.get("playtime_findings", [])]
    if playtime:
        fields.append(_field("⏱️ 플레이 시간별 추천 패턴 (상관, 인과 아님)", playtime))
    for row in metrics.get("positioning", []):
        fields.append(_field(f"📣 {names.get(row['app_id'], row['app_id'])} · {MATCH_MARKS.get(row.get('match'), row.get('match'))}",
                             f"상점 강조: {_cut(row.get('store_message'), 200)}\n리뷰 반응: {_cut(row.get('observed_feedback'), 400)}"))
    hypotheses = [i for i in market.get("insights", []) if str(i.get("insight_id", "")).startswith("mkt-hyp")]
    for n, item in enumerate(hypotheses, 1):
        fields.append(_field(f"💡 기회 가설 {n}", f"{_cut(item['finding'], 400)}\n→ {_cut(item.get('recommendation'), 450)}"))
    cards, current = [], []
    for item in fields:
        if current and (len(current) >= 25 or sum(len(f["name"]) + len(f["value"]) for f in current + [item]) > 5000):
            cards.append(current)
            current = []
        current.append(item)
    if current:
        cards.append(current)
    title = "🎯 포지셔닝 · 시장 기회 (검증 전 가설)"
    return [{"title": title if n == 0 else title + " (계속)", "color": COLORS["market"], "fields": chunk}
            for n, chunk in enumerate(cards)]


def market_embeds(market, language_reports=None, labels=None):
    names = _game_names(market)
    stats = market.get("metrics", {}).get("statistics", [])
    fields = []
    for row in stats:
        hours = row.get("median_playtime_minutes")
        playtime = f"\n플레이 중앙값 {round(hours / 60)}시간" if isinstance(hours, (int, float)) else ""
        groups = [f"{g['group']} {g['recommendation_pct']:g}% ({g['n']})" + (" ⚠️" if g.get("small_sample") else "")
                  for g in row.get("playtime_groups", [])]
        missing = f"\n시간 결측 {row['playtime_missing_n']}건" if row.get("playtime_missing_n") else ""
        fields.append(_field(names.get(row["app_id"], row["app_id"]),
                             f"추천율 **{row['recommendation_pct']}%**\n리뷰 {row['n']}건{playtime}{missing}"
                             + ("\n" + "\n".join(groups) if groups else ""), inline=True))
    cards = [*opportunity_embeds(market, names)]
    if language_reports:
        from .language_insights import compare_languages
        comparison = compare_languages(language_reports, names, labels)
        if comparison["common"]:
            fields.append(_field("🌐 모든 언어에서 반복된 반응", [f"• {x}" for x in comparison["common"][:6]]))
        for language, info in comparison["languages"].items():
            cards.append({"title": _cut(f"{FLAGS.get(language, '🌐')} {LANGUAGE_NAMES.get(language, language)} 리뷰 "
                                        f"({info['reviews']}건)", 256),
                          "color": COLORS["language"],
                          "fields": [_field("👍 강점 (추천 리뷰 중 언급 비율)", [f"• {x}" for x in info["strengths"]] or ["없음"]),
                                     _field("👎 불만 (비추천 리뷰 중 언급 비율)", [f"• {x}" for x in info["weaknesses"]] or ["표본 부족"]),
                                     _field("🔎 다른 언어와 다른 점", [f"• {x}" for x in info["distinct"]] or ["뚜렷한 차이 없음"])]})
    overview = {"title": "📊 시장 분석 · 경쟁작 리뷰", "color": COLORS["market"],
                "description": _cut(market.get("summary"), 700), "fields": fields, "footer": _footer(market)}
    if market.get("metrics", {}).get("statistics"):
        fields.append(_field("ℹ️ 플레이 시간 구간", "구간별 추천율(리뷰 수). ⚠️는 10건 미만이라 비교에 쓰지 않습니다."))
    note = {"color": COLORS["language"], "description": "언급 비율은 표본의 추천/비추천 리뷰 수를 분모로 계산했습니다. "
            "경쟁작 리뷰 관찰이라 자사 게임의 사실이 아니며, 언어는 국가의 대략적인 대리 지표입니다."}
    return [overview, *cards, *([note] if cards else [])]


def customer_embeds(customer):
    if not customer:
        return [{"title": "🧑‍🤝‍🧑 고객 분석", "color": COLORS["customer"], "description": "저장소에 Customer Agent 결과가 없습니다."}]
    insights = customer.get("insights", [])
    eligible = [i for i in insights if i.get("marketing_eligible")]
    lines = []
    for i in eligible:
        text = str(i["finding"]).replace("[내부 테스트] ", "")
        lines.append(f"• {_cut(text, 110)}")
    others = defaultdict(int)
    for i in insights:
        if not i.get("marketing_eligible"):
            others[i.get("source_type", "other")] += 1
    fields = [_field(f"✅ 홍보 근거로 쓸 수 있는 항목 ({len(eligible)}개)", lines or ["없음"])]
    if others:
        fields.append(_field("참고용 항목", ", ".join(f"{k} {v}개" for k, v in sorted(others.items())), inline=True))
    return [{"title": "🧑‍🤝‍🧑 고객 분석 · 플레이테스트", "color": COLORS["customer"],
             "description": _cut(customer.get("summary"), 700), "fields": fields, "footer": _footer(customer)}]


def trends_embeds(marketing, trends=None):
    reviews = marketing.get("expression_review") or []
    lines = []
    for r in reviews:
        mark = "📌" if r.get("preferred") else "✅" if r.get("selected") else "▫️"
        extra = f" · {r['duplicate_of']}와 같은 말" if r.get("duplicate_of") else ""
        lines.append(f"{mark} **{r['keyword']}** (영상 {r.get('videos')}개{extra}) — {_cut(r.get('meaning'), 60)}")
    topics = [k for k in marketing.get("ranked_keywords", []) if k.get("source") != "youtube_expression"]
    collected = (trends or {}).get("metrics", {}).get("candidate_count")
    description = (f"수집 후보 {collected}개 · 유행 표현 {len(reviews)}개" if collected is not None
                   else f"유행 표현 {len(reviews)}개")
    if marketing.get("required_expressions"):
        description += "\n초안에 쓴 지정 표현: **" + ", ".join(marketing["required_expressions"]) + "**"
    fields = [_field("💬 유행 표현 후보 (📌 지정 · ✅ 사용 가능 · ▫️ 제외)", lines or ["이번 수집에서 나온 표현이 없습니다."])]
    if topics:
        fields.append(_field("🎬 선택된 영상 트렌드", [f"• {_cut(k['keyword'], 80)} (점수 {k['score']})" for k in topics]))
    fields.append(_field("ℹ️ 참고", "뜻풀이는 LLM이 붙인 것이라 확인이 필요합니다. 상세 근거는 S3 marketing/latest.json의 expression_review에 있습니다."))
    return [{"title": "🔥 트렌드 · 유행 표현", "color": COLORS["trends"], "description": description,
             "fields": fields, "footer": _footer(marketing)}]


def drafts_embeds(marketing, features=None):
    header = {"title": "📝 홍보 초안 · 관리자 검토용", "color": COLORS["drafts"],
              "description": "자동 게시하지 않습니다. 검토 후 복사해서 사용하세요.",
              "fields": [_field("🎯 타깃", marketing["target_audience"]["segment"]),
                         _field("💡 핵심 메시지", marketing["strategy"]["message"])],
              "footer": _footer(marketing)}
    cards = [header]
    for channel, post in marketing["posts"].items():
        body = post["text"] + ("\n\n" + " ".join(post["hashtags"]) if post["hashtags"] else "")
        notes = [f"글자 수 {len(post['text'])}"]
        if post.get("llm_slang"):
            notes.append("LLM 추가 유행어: " + ", ".join(post["llm_slang"]))
        cards.append({"title": {"instagram": "📸 Instagram", "x": "𝕏 X", "steam": "🎮 Steam"}.get(channel, channel),
                      "color": COLORS.get(channel, COLORS["drafts"]), "description": _cut(body, 4000),
                      "footer": {"text": " · ".join(notes)}})
    warnings = [w for w in (marketing.get("warnings") or [])
                if not w.startswith(("Draft revision", "Cached trends", "Expression candidates dropped"))]
    if warnings:
        cards.append({"title": "⚠️ 검토 필요", "color": COLORS["warning"],
                      "description": _cut("\n".join(f"• {_korean_warning(w)}" for w in warnings), 4000)})
    return cards


def build_embeds(market, marketing, customer=None, trends=None, language_reports=None, labels=None):
    return {"market": market_embeds(market, language_reports, labels), "customer": customer_embeds(customer),
            "trends": trends_embeds(marketing, trends), "drafts": drafts_embeds(marketing)}


def _embed_size(embed):
    size = len(embed.get("title", "")) + len(embed.get("description", "")) + len((embed.get("footer") or {}).get("text", ""))
    return size + sum(len(f["name"]) + len(f["value"]) for f in embed.get("fields", []))


def pack_embeds(embeds, max_count=10, max_chars=5800):
    """Discord 제한(메시지당 카드 10개, 글자 합 6,000자)에 맞춰 카드를 메시지 단위로 묶는다."""
    messages, current, size = [], [], 0
    for embed in embeds:
        n = _embed_size(embed)
        if current and (len(current) >= max_count or size + n > max_chars):
            messages.append(current)
            current, size = [], 0
        current.append(embed)
        size += n
    if current:
        messages.append(current)
    return messages


def split_message(text, limit=LIMIT):
    chunks, current = [], ""
    for line in text.splitlines():
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


def _valid_webhook(url):
    parts = urlsplit(url or "")
    return (parts.scheme == "https" and parts.hostname in {"discord.com", "discordapp.com"}
            and parts.path.startswith("/api/webhooks/"))


def webhook_routes():
    """분야별로 쓸 (설정 이름, 주소). 주소 자체는 출력하지 않도록 설정 이름과 함께 돌려준다."""
    routes = {}
    for section in SECTIONS:
        name = WEBHOOK_ENV[section] if os.getenv(WEBHOOK_ENV[section]) else FALLBACK_ENV
        routes[section] = (name, os.getenv(name))
    bad = sorted({name for name, url in routes.values() if not _valid_webhook(url)})
    if bad:
        raise ValueError("Set a valid Discord webhook URL for: " + ", ".join(bad)
                         + f" (or set {FALLBACK_ENV} as the default)")
    return routes


def send_discord_report(market, marketing, customer=None, trends=None, language_reports=None, routes=None):
    """분야별 메시지를 각 채널로 보낸다. 주소를 모두 확인한 뒤에 보내므로 설정이 틀리면 아무것도 보내지 않는다.
    돌려주는 값: {분야: 사용한 설정 이름}"""
    routes = routes or webhook_routes()
    from .common import ROOT, load
    labels_path = ROOT/"config/voc_categories.json"
    labels = load(labels_path) if labels_path.exists() else {}
    sections = build_embeds(market, marketing, customer, trends, language_reports, labels)
    for section in SECTIONS:
        for embeds in pack_embeds(sections[section]):
            _post_embeds(routes[section][1], embeds)
    return {section: name for section, (name, _) in routes.items()}


def _post_embeds(url, embeds):
    """카드 묶음 하나를 보낸다. Discord가 너무 크다고(HTTP 413) 거절하면 반으로 나눠 다시 보낸다.
    카드 1개짜리도 413이면 더 나눌 수 없으므로 오류를 그대로 낸다."""
    try:
        http(url, payload={"embeds": embeds, "allowed_mentions": {"parse": []}}, retries=0)
    except RuntimeError as exc:
        if not str(exc).startswith("HTTP 413") or len(embeds) < 2:
            raise
        half = len(embeds) // 2
        _post_embeds(url, embeds[:half])
        _post_embeds(url, embeds[half:])



def _input_doc(store, namespace, ref, provided=None):
    """초안의 inputs에 기록된 run을 읽는다. provided는 저장소에 없는 입력(--customer-file 등)이며 run이 같을 때만 쓴다."""
    if not ref:
        return None
    if provided and provided.get("run_id") == ref.get("run_id") and provided.get("generated_at") == ref.get("generated_at"):
        return provided
    doc = store.load_run(namespace, ref.get("run_id"), ref.get("generated_at")) if ref.get("run_id") else None
    if doc is None:   # history 없이 latest만 쓰는 팀원 에이전트 대비: latest가 같은 run이면 쓴다
        latest = store.load_latest(namespace)
        if latest and latest.get("run_id") == ref.get("run_id") and latest.get("generated_at") == ref.get("generated_at"):
            doc = latest
    if doc is None:
        hint = " (pass the same --customer-file)" if namespace == "customer" else ""
        raise ValueError(f"{namespace} run {ref.get('run_id')} used by this draft is not in storage{hint}")
    return doc


def deliver_report(store, root, marketing, customer=None):
    """초안(marketing)과, 그 초안을 만들 때 쓴 입력 결과를 inputs의 run ID로 저장소에서 읽어 Discord로 보낸다.
    바로 보낼 때와 검토 후 보낼 때(--stage discord) 모두 같은 데이터가 나간다.
    customer: 저장소에 없는 Customer 결과(--customer-file)일 때만 넘긴다. 돌려주는 값: {분야: 사용한 설정 이름}"""
    import json
    if marketing.get("demo"):
        raise ValueError("Discord requires real marketing report")
    routes = webhook_routes()   # 설정이 틀리면 저장소를 읽기 전에 멈춘다
    inputs = marketing.get("inputs") or {}
    market = _input_doc(store, "market", inputs.get("market"))
    customer = _input_doc(store, "customer", inputs.get("customer"), customer)
    trends = _input_doc(store, "trends", inputs.get("trends"))
    language_reports = {}
    regional = (json.loads((root/"config/region_languages.json").read_text(encoding="utf-8"))
                .get(str(marketing.get("region", "")).upper()))
    if regional and inputs.get("regional_market"):
        language_reports[regional] = _input_doc(store, market_namespace(regional), inputs["regional_market"])
    # 초안에 쓰이지 않은 언어별 결과는 시장 카드의 참고 비교용으로 최신 결과를 쓴다.
    languages = json.loads((root/"config/review_sampling.json").read_text(encoding="utf-8")).get("split_languages", [])
    for language in languages:
        if language in language_reports:
            continue
        try:
            doc = store.load_latest(market_namespace(language))
        except Exception:
            doc = None
        if doc:
            language_reports[language] = doc
    language_reports = {k: language_reports[k] for k in languages if k in language_reports}
    return send_discord_report(market, marketing, customer, trends, language_reports, routes)
