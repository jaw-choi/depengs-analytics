"""명령행 옵션을 읽고 시장 분석 및 마케팅 파이프라인을 실행하는 진입점입니다."""
import argparse
import json
import sys
from pathlib import Path
from tools.common import ROOT
from tools.llm import LLM
from tools.s3_storage import ResultStore, market_namespace
from agents.market_agent import MarketIntelligenceAgent
from agents.marketing_agent import TrendMarketingAgent
from tools.discord_sender import deliver_report, webhook_routes

def main(argv=None, root=ROOT):
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT/".env")
    except ImportError:
        pass
    parser=argparse.ArgumentParser(description="Depengs GamePulse local analysis pipeline")
    parser.add_argument("--stage",choices=["all","market","marketing","discord"],default="all",
                        help="discord: 이미 저장된 최신 결과(검토한 초안)를 다시 만들지 않고 Discord로만 전송")
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--demo",action="store_true",help="Offline synthetic fixtures, no API or LLM calls")
    modes.add_argument("--cache",action="store_true",help="Use real cached raw data; still calls LLM")
    parser.add_argument("--provider",choices=["openai","ollama","bedrock"])
    parser.add_argument("--storage",choices=["local","s3"],help="Result storage backend (default: STORAGE_BACKEND or local)")
    parser.add_argument("--customer-file",type=Path,help="Customer Agent result JSON to use instead of storage customer/latest.json")
    parser.add_argument("--limit",type=int,default=200,help="Reviews per game")
    parser.add_argument("--sample",type=int,default=50,help="VOC sample per game")
    parser.add_argument("--language",default="all", help="Steam 리뷰 언어 (기본값: all). all-split: config/review_sampling.json의 split_languages를 언어별로 각각 실행")
    parser.add_argument("--region",default="KR")
    parser.add_argument("--send-discord",action="store_true",help="Explicit opt-in to deliver report")
    args=parser.parse_args(argv)
    if not 1<=args.sample<=args.limit<=1000:
        parser.error("Require 1 <= sample <= limit <= 1000")
    if args.language!="all" and args.stage!="market":
        parser.error("--language other than all is a separate comparison run: use it with --stage market")
    if args.stage=="discord" and (args.demo or args.cache):
        parser.error("--stage discord sends the stored real results; do not combine with --demo or --cache")
    if args.send_discord and (args.demo or args.stage=="market"):
        parser.error("Discord requires real marketing report")
    mode="demo" if args.demo else "cache" if args.cache else "live"
    try:
        store=ResultStore.from_env(root, demo=args.demo, backend=args.storage)
        if args.stage=="discord":
            marketing=store.load_latest("marketing", required=True)
            print(f"Discord: sending stored marketing report run {marketing['run_id']} ({marketing['generated_at'][:16]} UTC)")
            customer=json.loads(args.customer_file.read_text(encoding="utf-8")) if args.customer_file else None
            print_routes(deliver_report(store,root,marketing,customer))
            return 0
        if args.send_discord:
            webhook_routes()   # 웹훅 설정이 틀리면 분석·LLM 호출 전에 멈춘다
        llm=None if args.demo else LLM(args.provider)
        market=None
        if args.stage in ("all","market"):
            languages=[args.language]
            if args.language=="all-split":
                languages=json.loads((root/"config/review_sampling.json").read_text(encoding="utf-8"))["split_languages"]
            failed=[]
            for language in languages:
                agent=MarketIntelligenceAgent(llm, store)
                try:
                    market=agent.run(root=root,mode=mode,limit=args.limit,sample=args.sample,language=language)
                except Exception as exc:
                    if len(languages)==1:
                        raise
                    failed.append(language)
                    print(f"Market [{language}] failed: {type(exc).__name__}: {exc}",file=sys.stderr)
                    continue
                tag="" if language=="all" else f" [{language}]"
                print(f"Market{tag}: {market['metrics']['review_count']} reviews; VOC sample {market['metrics']['voc_sample_n']}; "
                      f"{len(market['insights'])} insights")
                print("  saved:", agent.saved["latest"] or agent.saved["history"])
            if failed:
                raise RuntimeError(f"Market failed for: {', '.join(failed)}")
        if args.stage in ("all","marketing"):
            customer=json.loads(args.customer_file.read_text(encoding="utf-8")) if args.customer_file else None
            agent=TrendMarketingAgent(llm, store)
            marketing=agent.run(market,root=root,mode=mode,region=args.region,customer=customer)
            print(f"Marketing: {len(marketing['ranked_keywords'])} selected trends; "
                  f"{len(marketing['used_insights'])} insights cited; draft only")
            print("  saved:", agent.saved["latest"] or agent.saved["history"])
            for warning in marketing["warnings"]:
                print("Warning:",warning)
            if args.send_discord:
                # 전송은 에이전트와 분리된 단계: 저장된 초안과 그 입력 run을 저장소에서 읽어 보낸다.
                try:
                    print_routes(deliver_report(store,root,marketing,customer))
                except Exception as exc:
                    print(f"Failed: Discord delivery: {type(exc).__name__}: {exc} "
                          f"(draft saved; retry with --stage discord)",file=sys.stderr)
                    return 1
        print("Results:", root/("outputs/demo" if args.demo else "outputs"))
        return 0
    except Exception as exc:
        print(f"Failed: {type(exc).__name__}: {exc}",file=sys.stderr)
        return 1

def print_routes(routes):
    for section,name in routes.items():
        print(f"  Discord {section}: sent via {name}")

if __name__=="__main__":
    raise SystemExit(main())
