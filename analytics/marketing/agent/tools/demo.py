"""외부 서비스 없이 오프라인 데모에 사용할 합성 입력 데이터를 만듭니다."""
from .common import now

def fixtures():
    games=[{"app_id":i,"name":f"가상 경쟁 게임 {i}","description":"Wave defense with strategy and upgrades.","demo":True} for i in (1,2,3)]
    texts=["Great strategy and upgrades.","Too difficult, tutorial is unclear.","Fun strategy but repetitive.","The game crashes.","Enjoy the upgrade system.","Difficult but interesting strategy."]
    reviews=[{"app_id":g["app_id"],"review_id":f"demo-{g['app_id']}-{i}","text":t,"recommended":i not in (1,3),"playtime_minutes":(i+1)*45,"created_at":now(),"language":"english","votes_up":0,"source_url":None} for g in games for i,t in enumerate(texts)]
    trends=[{"keyword":"시간 순삭","source":"demo","trend_type":"synthetic","region":"KR","collected_at":now(),"popularity_raw":"1000","source_url":None},{"keyword":"전략게임","source":"demo","trend_type":"synthetic","region":"KR","collected_at":now(),"popularity_raw":"800","source_url":None}]
    return games,reviews,trends
