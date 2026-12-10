# Depengs 성능 모니터링 (EKS · Prometheus · Grafana · ArgoCD)

게임 클라이언트가 30초마다 보내는 `perf_sample`을 집계해서, Grafana에서 FPS·CPU·메모리와 화면 속 개체 수의 관계를 보고 최적화 대상을 찾는다.

```
게임(perf_sample) → API Gateway → Lambda 수집기 → Firehose → S3 → Athena(events_live)
                                                                  │
EKS ┌─────────────────────────────────────────────────────────────┼──────┐
    │ perf-exporter(ECR 이미지) ── 5분마다 Athena 집계 ──────────────┘      │
    │      │ /metrics                                                     │
    │ Prometheus ── 60초마다 수집 + 클러스터 자체 감시                      │
    │      │                                                              │
    │ Grafana ── Prometheus(집계) + Athena(원본 상세) → 대시보드             │
    │ ArgoCD ── Git analytics/k8s/apps → 위 구성 자동 반영                  │
    └─────────────────────────────────────────────────────────────────────┘
```

## 왜 이렇게 했나
- 플레이어 PC는 Prometheus가 직접 가져갈 수 없다(공유기 뒤, 외부 쓰기 창구를 열면 보안 문제). 그래서 기존 수집 경로로 S3·Athena에 쌓고, EKS 안의 Exporter가 읽어서 Prometheus 수치로 바꾼다.
- Exporter는 PC ID를 내보내지 않는다. 빌드·적 수 구간·사양 구간별 집계만 내보낸다.
- Grafana·Exporter는 IRSA로 Athena 읽기 권한만 받는다(키 없음).
- Grafana는 외부에 열지 않고 `kubectl port-forward`로만 본다. 관리자 비밀번호는 직접 만든 Secret.
- ArgoCD: 설정을 Git에 올리면 클러스터가 그대로 맞춰진다(수동 kubectl 배포 없음).

## 파일
| 경로 | 내용 |
|---|---|
| `../perf/exporter.py`, `Dockerfile` | Exporter(테스트: `python ../perf/tests/test_exporter.py`) |
| `eks/cluster.yaml` | eksctl 클러스터(t3.large 2대, NAT 1개, IRSA 역할 2개) |
| `eks/perf-athena-policy.json` | Athena 읽기 전용 IAM 정책 |
| `argocd/apps.yaml` | ArgoCD 앱 3개: monitoring(Helm), perf-exporter, perf-dashboards |
| `apps/perf-exporter/` | Deployment·Service·ServiceMonitor |
| `apps/dashboards/` | Grafana 대시보드 JSON(ConfigMap) |

## 비용(대략)
EKS 컨트롤 플레인 $0.10/h + t3.large 2대 약 $0.21/h + NAT 약 $0.06/h ≈ **하루 $9**. 발표 후 삭제(맨 아래).
기존 예산 알림(월 $20)이 울릴 수 있다.

## 실행 순서 (PowerShell, `C:\Project-GGD`, 프로필 jae)

### 1. 수집 Lambda에 perf_sample 허용 (API가 $LATEST를 호출하므로 즉시 반영)
```powershell
cd C:\Project-GGD\analytics\lambda
python test_lambda_function.py
Compress-Archive -Force lambda_function.py $env:TEMP\collector.zip
aws lambda update-function-code --function-name game-event-collector --zip-file fileb://$env:TEMP\collector.zip --publish --profile jae --region ap-northeast-2 --query "{v:Version,sha:CodeSha256}"
```
> 이 단계 전에 새 빌드로 플레이하면 perf_sample이 400으로 버려진다. 꼭 먼저.

### 2. 게임 빌드·확인
Visual Studio에서 Release x64 빌드 → 한 판 1분 이상 플레이 → 다음 쿼리로 확인(Athena 콘솔):
```sql
SELECT event_time_kst, app_version, props FROM game_analytics.events_live
WHERE event_name = 'perf_sample' ORDER BY event_time_kst DESC LIMIT 5;
```

### 3. Athena 작업 그룹·IAM 정책
```powershell
cd C:\Project-GGD\analytics\k8s
aws athena create-work-group --name depengs-perf --profile jae --region ap-northeast-2 --configuration "ResultConfiguration={OutputLocation=s3://game-analytics-export-137604529564/athena-results/perf/},EnforceWorkGroupConfiguration=true,BytesScannedCutoffPerQuery=1073741824"
aws iam create-policy --policy-name depengs-perf-athena-read --policy-document file://eks/perf-athena-policy.json --profile jae
```

### 4. EKS 클러스터 (약 20분)
```powershell
$env:AWS_PROFILE = "jae"
eksctl create cluster -f eks/cluster.yaml
kubectl get nodes
```

### 5. Exporter 이미지 → ECR
```powershell
aws ecr create-repository --repository-name depengs-perf-exporter --image-tag-mutability IMMUTABLE --image-scanning-configuration scanOnPush=true --region ap-northeast-2
aws ecr get-login-password --region ap-northeast-2 | docker login --username AWS --password-stdin 137604529564.dkr.ecr.ap-northeast-2.amazonaws.com
docker build --platform linux/amd64 --provenance=false -t 137604529564.dkr.ecr.ap-northeast-2.amazonaws.com/depengs-perf-exporter:v1 ..\perf
docker push 137604529564.dkr.ecr.ap-northeast-2.amazonaws.com/depengs-perf-exporter:v1
```

### 6. ArgoCD 설치
```powershell
kubectl create namespace argocd
kubectl apply -n argocd --server-side -f https://raw.githubusercontent.com/argoproj/argo-cd/stable/manifests/install.yaml
kubectl -n argocd rollout status deploy/argocd-server
```
ArgoCD가 읽는 저장소는 공개 설정 저장소 `jaw-choi/depengs-analytics`(main)라 인증 등록이 필요 없다.
게임 저장소(Project-GGD, 비공개)에는 ArgoCD 권한을 주지 않는다.

### 7. Grafana 관리자 비밀번호(직접 정함) → ArgoCD 앱 등록
`jaw-choi/depengs-analytics`의 main에 push한 뒤:
```powershell
kubectl create namespace monitoring
kubectl -n monitoring create secret generic grafana-admin --from-literal=admin-user=admin --from-literal=admin-password=<비밀번호>
kubectl apply -f argocd/apps.yaml
kubectl -n argocd get applications
```
세 앱이 모두 `Synced / Healthy`가 될 때까지 기다린다(첫 동기화 3~5분).

### 8. 보기
```powershell
kubectl -n monitoring port-forward svc/kps-grafana 3000:80        # http://localhost:3000  → 대시보드 "Depengs 플레이 성능"
kubectl -n argocd port-forward svc/argocd-server 8080:443         # https://localhost:8080 (admin / 아래 명령의 값)
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath="{.data.password}" | %{ [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($_)) }
```

## Exporter 새 버전 배포 (ArgoCD 흐름)
1. `analytics/perf` 수정 → 테스트
2. 새 태그로 빌드·push (`:v2`, 태그는 덮어쓸 수 없음)
3. `apps/perf-exporter/perf-exporter.yaml`의 이미지 태그를 `v2`로 바꿔 커밋·push
4. ArgoCD가 자동으로 반영(약 3분). 되돌리기 = 태그를 되돌린 커밋

## 삭제 (발표 후)
```powershell
eksctl delete cluster -f eks/cluster.yaml --disable-nodegroup-eviction
aws ecr delete-repository --repository-name depengs-perf-exporter --force --region ap-northeast-2
aws athena delete-work-group --work-group depengs-perf --recursive-delete-option --region ap-northeast-2
aws iam delete-policy --policy-arn arn:aws:iam::137604529564:policy/depengs-perf-athena-read
```
수집 Lambda·게임의 perf_sample은 그대로 두면 이후 최적화 전후 비교에 계속 쓸 수 있다.
