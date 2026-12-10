"""게임별 장르 채우기: steam_profile에 나온 appid의 장르를 스팀 상점 공개 정보에서 가져와 JSON Lines로 저장.
사용: python3 enrich_genres.py appids.txt app_genres.jsonl   (appids.txt: 한 줄에 appid 하나, Athena로 뽑은 목록)
결과 파일을 s3://game-analytics-export-137604529564/steam_meta/app_genres/ 에 올리면 app_genres 테이블로 조회된다.
상점 API는 요청 수 제한이 있어 1.5초 간격으로 호출한다(개인정보 없음: 게임 정보만).
"""
import json, sys, time, urllib.request

def genres(appid):
    url = f"https://store.steampowered.com/api/appdetails?appids={appid}&l=english&filters=basic,genres"
    with urllib.request.urlopen(url, timeout=10) as r:
        data = json.loads(r.read().decode("utf-8")).get(str(appid), {})
    if not data.get("success"):
        return None
    d = data.get("data") or {}
    return {"appid": int(appid), "name": d.get("name", ""), "genres": [g.get("description", "") for g in d.get("genres", [])]}

def main(src, dst):
    appids = [l.strip() for l in open(src, encoding="utf-8") if l.strip().isdigit()]
    with open(dst, "w", encoding="utf-8") as out:
        for i, appid in enumerate(appids, 1):
            try:
                row = genres(appid)
                if row: out.write(json.dumps(row, ensure_ascii=False) + "\n")
            except Exception as e:  # 한 게임 실패해도 계속
                print(f"{appid}: {type(e).__name__}", file=sys.stderr)
            if i % 50 == 0: print(f"{i}/{len(appids)}", file=sys.stderr)
            time.sleep(1.5)

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
