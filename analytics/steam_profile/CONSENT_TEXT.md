# 데이터 제공 동의(선택) — 문구 초안

> 초안이다. 공개 전에 개인정보보호위원회 안내 자료나 전문가 검토로 확인한다(법률 자문 아님).
> 게임 안 동의 창(`SteamProfileConsent.cpp`)의 짧은 문구와 이 상세 안내가 서로 맞아야 한다.
> 문구나 수집 항목을 바꾸면 `SteamProfileConsent::kVersion`을 올려 다시 동의를 받는다.

## 게임 안 동의 창(짧은 문구)
- 제목: 데이터 제공 동의 (선택)
- 본문(2줄): 스팀 프로필에 공개된 보유 게임·플레이 시간·위시리스트를 / 게임 개선 분석에 써도 될까요? (거절해도 게임 영향 없음)
- 안내(2줄): 누구인지 모르게 저장하고, 6개월 뒤 자동 삭제해요. / 메인 메뉴 오른쪽 아래에서 언제든 바꿀 수 있어요.
- 위치: 화면 가운데. 줄당 약 30자 이내(길면 글자가 작아짐). "6개월"은 노란색 강조
- 버튼: [동의] [동의 안 함] — A = 동의, D = 동의 안 함, Enter = 고른 버튼. 처음 선택은 '동의 안 함'

## 상세 안내(스팀 상점·게임 폴더·웹페이지에 게시)

| 항목 | 내용 |
|---|---|
| 수집 항목 | 스팀 프로필에 **공개로 설정된** 보유 게임 목록과 게임별 누적·최근 2주 플레이 시간, 공개 위시리스트(게임과 추가 날짜). 스팀 계정 식별값은 서버에서 즉시 되돌릴 수 없는 값으로 바꾸며 원본은 저장하지 않음 |
| 수집 방법 | 동의한 경우에만, 게임이 스팀 인증 티켓을 서버로 보내고 서버가 스팀 Web API로 조회 |
| 이용 목적 | 게임 난이도·튜토리얼·콘텐츠 개선을 위한 통계 분석(비슷한 장르 경험과 게임 진행의 관계 등). 결과는 5명 이상 묶음 통계로만 이용하며 개인을 특정하지 않음 |
| 보유 기간 | 마지막 수집 후 6개월(180일) 뒤 자동 삭제. 동의 철회 시 즉시 삭제 |
| 거부 권리 | 동의하지 않을 수 있으며, 거부해도 게임 이용에 아무 제한이 없음 |
| 변경·철회 방법 | 메인 메뉴 오른쪽 아래 "데이터 제공 동의: … [변경]" → 같은 창에서 다시 선택 (설정 초기화와는 별개) |
| 제3자 제공 | 없음 |
| 보관 위치 | Amazon Web Services 서울 리전(ap-northeast-2), 저장 시 암호화 |

---

# Optional data sharing — draft (English)

- Title: Optional data sharing
- Body (2 lines): May we analyze your public Steam library, playtime and wishlist / to improve the game? Declining will not affect gameplay.
- Note (2 lines): Your Steam ID is not stored. Data is auto-deleted after 6 months. / Change your choice anytime at the bottom right of the main menu.

| Item | Details |
|---|---|
| Data | Owned games with total and last-2-weeks playtime, and wishlist (game and date added), **only if public** on your Steam profile. Your Steam account ID is turned into an irreversible value on our server; the original is not stored |
| Purpose | Statistical analysis to improve difficulty, tutorial and content. Results are used only as aggregates of 5+ players |
| Retention | Deleted automatically 180 days after the last collection, or immediately on withdrawal |
| Your choice | Optional. Declining has no effect on gameplay. Change or withdraw anytime via "Data sharing: … [Change]" at the bottom right of the main menu |
| Sharing | Not shared with third parties |
| Storage | Amazon Web Services, Seoul region, encrypted at rest |
