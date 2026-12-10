# 로컬 Grafana (EKS 없이 보기)

EKS를 지운 뒤에도 같은 대시보드를 내 PC에서 본다. 데이터는 S3·Athena에 그대로 있으므로 잃는 것이 없다.

| 컨테이너 | 역할 |
|---|---|
| grafana | 화면. Athena 직접 조회 + Prometheus |
| prometheus | Exporter 수치 저장(7일) |
| exporter | 5분마다 Athena 집계 → Prometheus 수치(EKS와 같은 코드, 로컬 빌드) |

대시보드 3개: 플레이 분석·플레이 성능(`../k8s/apps/dashboards`), 파이프라인 상태(`./dashboards`, CloudWatch).
같은 구성을 EC2에서 24시간 돌리려면 `../monitoring-ec2/README.md`(docker-compose.ec2.yml 사용).

## 실행
```powershell
cd C:\depengs-analytics\analytics\local-grafana
Copy-Item .env.example .env      # .env 의 GRAFANA_ADMIN_PASSWORD 를 바꾼다
docker compose up -d --build
```
→ http://localhost:3001 (admin / .env 의 비밀번호) → Dashboards → Depengs 폴더

## 끄기
```powershell
docker compose down            # 데이터(볼륨)는 남김
docker compose down -v         # Prometheus·Grafana 저장 데이터까지 삭제
```

## 주의
- AWS 자격 증명은 내 PC의 `~/.aws`(프로필 jae)를 읽기 전용으로 쓴다. 프로필이 SSO 방식이면 먼저 `aws sso login --profile jae`.
- 쿼리는 Athena 작업 그룹 `depengs-perf`(1GB 스캔 제한)로만 실행된다. 작업 그룹을 지웠다면 다시 만들어야 한다(../k8s/README.md 3단계).
- 포트는 127.0.0.1 에만 열린다.
