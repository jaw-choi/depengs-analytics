# ggd-ops: Depengs 게임 운영 데이터 MCP 서버

AI(Claude 등)가 플레이 데이터를 **직접 조회·분석**할 수 있게 해 주는 커스텀 MCP 서버.
"노말 모드에서 어디서 많이 져?" 같은 질문을 하면, AI가 스키마를 확인하고 → SQL을 만들어 → 읽기 전용으로 실행하고 → 결과로 개선안을 제안한다.

```
개발자 질문 → Claude → [ggd-ops MCP] → SQL 안전 검사 → Athena(읽기 전용 작업그룹) → events_live 뷰 → 결과·비용
```

## 도구

| 도구 | 하는 일 |
|---|---|
| `get_schema` | 컬럼, 이벤트 23종과 속성, SQL 작성 요령(게임 코드에서 추출한 `event_catalog.json`) |
| `run_query(sql, max_rows)` | 읽기 전용 SQL 실행. 결과 행·스캔량·예상 비용 반환 |
| `playtest_report(date, gap_sec, include_dev)` | 플테 하루치 분석 5종 한 번에(`../athena/queries_playtest.sql` 재사용) |

## 안전장치 (3겹)

1. **SQL 검사**(`sql_guard.py`): 한 문장·SELECT만, `game_analytics.events_live`만 읽기, LIMIT 강제(최대 1000행)
2. **IAM 읽기 전용 사용자**(`iam_policy.json`): Athena는 `ggd-readonly` 작업그룹에서만, Glue는 조회만, S3는 이벤트 읽기 + 자기 결과 폴더 쓰기만 → 검사를 통과해도 테이블 삭제·수정 불가
3. **작업그룹 스캔 상한**: 쿼리 1개당 1GB 넘게 읽으면 Athena가 자동 취소 → 비용 폭주 방지

## 테스트 (AWS 없이)

```powershell
cd C:\Project-GGD\analytics\mcp
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m pytest tests -q        # 19개: 위험 SQL 9종 거부, 행 제한, 리포트 정답 비교, Athena 응답 처리
```

시연용 가짜 데이터(`sample_data.py`): 현장 PC 1대에 30명이 돌아가며 53판, 노말 16스테이지에 일부러 난이도 벽을 넣음.
→ `playtest_report`가 참가자 30명과 16스테이지 벽을 찾아내는지로 검증.

## 실제 데이터 연결 (한 번만)

1. **작업그룹 만들기**(CloudShell, 관리자 권한):
   ```bash
   aws athena create-work-group --name ggd-readonly --region ap-northeast-2 \
     --configuration 'ResultConfiguration={OutputLocation=s3://game-analytics-export-137604529564/athena-results/ggd-ops/},EnforceWorkGroupConfiguration=true,BytesScannedCutoffPerQuery=1073741824,PublishCloudWatchMetricsEnabled=true'
   ```
2. **읽기 전용 IAM 사용자** `ggd-ops-mcp` 생성 → `iam_policy.json`을 인라인 정책으로 연결 → 액세스 키 발급(콘솔에서 본인이 직접)
3. **PC에 프로필 등록**: `aws configure --profile ggd-ops` (키는 본인이 입력, 리전 `ap-northeast-2`)
4. **Claude에 연결**: Claude 데스크톱 앱 설정의 MCP 서버 설정(`claude_desktop_config.json`)에 추가
   ```json
   {
     "mcpServers": {
       "ggd-ops": {
         "command": "C:\\Project-GGD\\analytics\\mcp\\.venv\\Scripts\\python.exe",
         "args": ["C:\\Project-GGD\\analytics\\mcp\\server.py"],
         "env": { "GGD_AWS_PROFILE": "ggd-ops" }
       }
     }
   }
   ```
   시연 모드는 `"env": { "GGD_BACKEND": "duckdb" }`.
   Claude Code: `claude mcp add ggd-ops -e GGD_AWS_PROFILE=ggd-ops -- C:\Project-GGD\analytics\mcp\.venv\Scripts\python.exe C:\Project-GGD\analytics\mcp\server.py`

## 환경 변수

| 이름 | 기본값 | 설명 |
|---|---|---|
| `GGD_BACKEND` | `athena` | `duckdb`면 오프라인 시연 |
| `GGD_AWS_PROFILE` | (기본 프로필) | 읽기 전용 프로필 이름 |
| `GGD_ATHENA_WORKGROUP` | `ggd-readonly` | 스캔 상한이 걸린 작업그룹 |
| `GGD_QUERY_TIMEOUT_S` | `60` | 이 시간 넘으면 쿼리 중단 |

## 사용 예시 질문
- "12/10 플테 리포트 뽑고, 가장 문제 되는 구간 3개랑 개선안 알려줘"
- "노말 모드에서 15~17스테이지에 진 판들은 합성을 몇 번 했어? 클리어한 판이랑 비교해 줘"
- "배속을 2배로 오래 쓴 판이 더 멀리 갔어?"
