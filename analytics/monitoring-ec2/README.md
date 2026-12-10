# 모니터링 EC2 (EKS 대신)

EC2 1대(t3.small)에서 `../local-grafana/docker-compose.ec2.yml`(Grafana + Prometheus + Exporter)을 돌린다.
EKS 없이 지금까지 만든 것 전체를 한 화면에서 본다.

| 대시보드 | 데이터 | 보는 것 |
|---|---|---|
| Depengs 파이프라인 상태 | CloudWatch | API 요청·오류, 수집 Lambda 오류·제한·지연, Firehose 전달, DynamoDB, 고객 에이전트 성공·실패, 에이전트 Lambda, 스케줄러, Bedrock |
| Depengs 플레이 분석 | Athena | 판 결과, 패배 스테이지, 재시작 vs 이탈, 확률 검증, 버전 비교 |
| Depengs 플레이 성능 | Prometheus(Exporter) + Athena | FPS·CPU·메모리, 적 수 구간별, 사양별, 끊김 Top 30 |

## 보안
- 보안 그룹 인바운드 0개. 접속은 SSM 포트 포워딩만(포트를 인터넷에 열지 않음).
- 인스턴스 역할: SSM 접속 + Athena(`depengs-perf` 작업 그룹)·Glue·S3(이벤트 읽기, 결과 쓰기) + CloudWatch 지표 읽기. 키 없음.
- Grafana 관리자 비밀번호: 부팅 때 무작위 생성 → SSM Parameter Store `/depengs/monitoring/grafana-admin-password`(SecureString)에만 저장.
- IMDSv2 강제, 디스크 암호화.

## 비용(서울)
t3.small 약 $0.62/일 + 디스크 20GB·공인 IPv4 약 $0.18/일 ≈ **하루 $0.8**. 쓰지 않을 땐 인스턴스 중지(디스크만 과금).

## 배포 (CloudShell)
```bash
curl -sO https://raw.githubusercontent.com/jaw-choi/depengs-analytics/main/analytics/monitoring-ec2/template.yaml
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
SUBNET=$(aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC Name=default-for-az,Values=true --query 'Subnets[0].SubnetId' --output text)
aws cloudformation deploy --template-file template.yaml --stack-name depengs-monitoring \
  --capabilities CAPABILITY_NAMED_IAM --parameter-overrides VpcId=$VPC SubnetId=$SUBNET
```
설치는 부팅 후 5~8분(Docker·이미지·Exporter 빌드). 진행 확인: Session Manager로 접속해 `sudo tail /var/log/depengs-setup.log` → `SETUP-DONE`.

## 접속 (내 PC)
1. [Session Manager 플러그인](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) 설치(한 번만)
2. 비밀번호 확인:
   ```powershell
   aws ssm get-parameter --name /depengs/monitoring/grafana-admin-password --with-decryption --query Parameter.Value --output text --profile jae --region ap-northeast-2
   ```
3. 포트 포워딩(창을 열어 둔 동안만 연결됨):
   ```powershell
   aws ssm start-session --target <InstanceId> --document-name AWS-StartPortForwardingSession --parameters portNumber=3001,localPortNumber=3001 --profile jae --region ap-northeast-2
   ```
4. http://localhost:3001 → admin / 위 비밀번호 → Dashboards → Depengs

## 대시보드 갱신
Git에 push한 뒤 인스턴스에서: `cd /opt/depengs && sudo git pull && cd analytics/local-grafana && sudo docker compose -f docker-compose.ec2.yml up -d --build`

## 정리
```bash
aws cloudformation delete-stack --stack-name depengs-monitoring
aws ssm delete-parameter --name /depengs/monitoring/grafana-admin-password
```
