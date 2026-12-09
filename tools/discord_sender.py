"""명시적으로 요청된 경우 분석 요약을 Discord 웹훅으로 전송합니다."""
import os
from urllib.parse import urlsplit
from .common import http

LIMIT = 1900  # Discord 메시지 2,000자 제한보다 작게 분할


def format_report(market, marketing, customer=None):
    """사람이 읽기 쉬운 요약 리포트. 근거 인사이트 ID와 출처를 함께 표시한다."""
    tag = "[DEMO] " if marketing.get("demo") else ""
    lines = [f"**{tag}Depengs GamePulse 분석 리포트** ({marketing['generated_at'][:16]} UTC, run {marketing.get('run_id')})",
             "검토 상태: 관리자 검토 필요 초안 (자동 게시 안 함)", "",
             "**시장 분석 (Market Agent)**", market.get("summary") or "-"]
    for row in market.get("metrics", {}).get("statistics", []):
        name = next((g.get("name") for g in market["metrics"].get("games", []) if g["app_id"] == row["app_id"]), row["app_id"])
        lines.append(f"- {name}: 리뷰 {row['n']}건, 표본 추천율 {row['recommendation_pct']}%")
    lines += ["", "**고객 분석 (Customer Agent)**",
              (customer or {}).get("summary") or ("연동됨" if marketing["inputs"].get("customer") else "결과 없음")]
    lines += ["", "**타깃 / 전략**", f"- 타깃: {marketing['target_audience']['segment']}",
              f"- 메시지: {marketing['strategy']['message']}", "", "**트렌드 키워드 (점수)**"]
    lines += [f"- {k['keyword']} ({k['source']}, {k['score']})" for k in marketing["ranked_keywords"]] or ["- 선정된 트렌드 없음"]
    lines += ["", "**채널별 초안**"]
    for channel, post in marketing["posts"].items():
        lines.append(f"- [{channel}] {post['text']} {' '.join(post['hashtags'])}".rstrip())
    lines += ["", "**사용한 인사이트**"]
    lines += [f"- {u['ref']} ({u['source_type']}, {u['usage']})" for u in marketing["used_insights"]] or ["- 없음"]
    if marketing.get("warnings"):
        lines += ["", "**경고**", *(f"- {w}" for w in marketing["warnings"])]
    return "\n".join(lines)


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


def send_discord_report(market, marketing, customer=None):
    url = os.getenv("DISCORD_WEBHOOK_URL")
    if not url or urlsplit(url).scheme != "https" or urlsplit(url).hostname not in {"discord.com","discordapp.com"} or not urlsplit(url).path.startswith("/api/webhooks/"):
        raise ValueError("Set a valid DISCORD_WEBHOOK_URL")
    for chunk in split_message(format_report(market, marketing, customer)):
        http(url, payload={"content": chunk, "allowed_mentions": {"parse": []}}, retries=0)
