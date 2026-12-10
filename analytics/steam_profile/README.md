# 스팀 프로필 분석(동의 기반) — 켜는 방법

상태: **코드만 완성, 꺼져 있음.** 아래 순서를 모두 마치고 검토한 뒤 켠다.

## 무엇을 하나
- 게임 첫 실행 때 "데이터 제공 동의(선택)"를 묻는다(스팀 실행일 때만). 거절해도 게임에 영향 없음.
- 동의하면 게임이 스팀 웹 API 티켓을 `/steam-link`로 보낸다.
- Lambda `steam-profile-link`가 티켓을 스팀에 검증해 **실제 그 플레이어인지** 확인한 뒤,
  SteamID를 비밀 소금 HMAC으로 바꾼 `player_hash`로만 저장한다(원본 SteamID·티켓은 저장·로그 안 함).
- 가져오는 것: 보유 게임·플레이 시간(프로필 게임 정보가 공개일 때만), 공개 위시리스트.
- 저장: `s3://game-analytics-export-137604529564/steam_profile/player=<hash>/profile.json` (최신 값 덮어쓰기)
- 철회(메인 메뉴 오른쪽 아래 "데이터 제공 동의 [변경]" → 동의 안 함): 서버가 해당 폴더 삭제. 보관: 마지막 수집 후 180일 자동 삭제.

## 켜는 순서
1. **스팀웍스 발행사 Web API 키** 만들기(관리자 권한): 사용자 및 권한 → 그룹 관리 → 발행사 그룹 → Web API 키.
2. **비밀 저장(Secrets Manager)**: 이름 `ggd/steam-profile`, 값
   `{"publisher_key":"<키>","appid":<실행할 앱 ID>,"hash_salt":"<32자 이상 임의 문자열>"}`
   - hash_salt는 한 번 정하면 바꾸지 않는다(바꾸면 같은 사람이 다른 사람으로 보임). 저장소·문서에 적지 않는다.
3. **IAM 역할** `steam-profile-link-role`: `iam_policy.json` 권한만 부여(최소 권한).
4. **Lambda** `steam-profile-link`: Python, 핸들러 `lambda_function.lambda_handler`, 제한 시간 15초,
   환경 변수 `SECRET_ID=ggd/steam-profile`.
5. **API Gateway** `game-analytics-api`에 경로 `POST /steam-link` → 위 Lambda 연결. 경로별 쓰로틀(예: 초당 5).
6. **S3 수명 주기**: `lifecycle.json` 규칙 추가(기존 규칙이 있으면 합쳐서 넣기).
7. **분석 이벤트 허용**: 이벤트 수집 Lambda 허용 목록에 `consent` 추가(다음 버전).
8. **게임**: `SteamProfileConsent.h`의 `kEnabled`를 `true`로 → 스팀 SDK 넣고 빌드 → 스팀으로 실행해 확인.
9. **개인정보 안내**: 스팀 상점/게임 폴더에 개인정보 처리 안내(`CONSENT_TEXT.md` 초안) 게시.

## 확인 방법
- 동의 → CloudWatch 로그에 `{"event":"link","player_hash":"앞 12자",...}` (SteamID 없음 확인)
- S3에 `steam_profile/player=.../profile.json` 생성 확인
- 메인 메뉴 [변경]에서 동의 → 동의 안 함 → 로그 `unlink`, S3 폴더 삭제 확인 (설정 초기화로는 철회되지 않아야 함)

## 확인이 더 필요한 것
- 위시리스트 API(`IWishlistService/GetWishlist`)의 정확한 주소·키 요구 사항. 실패해도 `wishlist_status=unavailable`로 저장하고 나머지는 계속 처리한다.
