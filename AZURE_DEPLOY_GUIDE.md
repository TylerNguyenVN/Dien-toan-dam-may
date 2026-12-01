# Hướng dẫn Deploy Project 09 lên Azure (Azure for Students $100 — Không cần thẻ)

Kiến trúc triển khai thật trên Azure gồm:
- **Azure Container Apps (`ca-csvlab09-api`)**: Web Dashboard + FastAPI API (HTTPS public, `revision_mode = Multiple` để demo rollback).
- **Azure Container Apps (`ca-csvlab09-worker`)**: Background Ingestion Worker (không mở cổng Internet, chỉ đọc queue).
- **Azure Service Bus (`Basic`)**: Durable Queue + Dead-Letter Queue tích hợp Outbox Relay & Consumer Deduplication.
- **Azure Database for PostgreSQL Flexible Server (`B_Standard_B1ms`)**: Đặt hoàn toàn trong Private VNet Subnet + Private DNS (tắt hoàn toàn public IP).
- **Azure Blob Storage (`Standard_LRS`, Private)**: Tắt public blob access, bật versioning; API proxy stream file tải xuống.
- **Azure Key Vault + Managed Identity**: Lưu `DATABASE_URL` và API tokens, phân quyền RBAC tối thiểu (Least Privilege).
- **Azure Log Analytics + Monitor Alert**: Thu structured JSON logs và bắn email cảnh báo khi có `JOB_FAILED`.

---

## Bước 1: Kiểm tra Region hợp lệ trên Azure Cloud Shell
Mở **Azure Cloud Shell (Bash)** trên `portal.azure.com` và chạy:

```bash
for r in koreacentral eastasia malaysiawest indiasouthcentral uaenorth; do
  echo "=== $r ==="
  az postgres flexible-server list-skus --location $r --query "[0].supportedFlexibleServerEditions[?name=='Burstable'].supportedServerSkus[?name=='Standard_B1ms'].name" -o tsv 2>/dev/null || echo "NOT_AVAILABLE"
done

for p in Microsoft.App Microsoft.DBforPostgreSQL Microsoft.ServiceBus Microsoft.Storage Microsoft.KeyVault Microsoft.ContainerRegistry Microsoft.OperationalInsights Microsoft.Insights; do
  az provider register --namespace $p --no-wait
done
```
Chọn một vùng có `Standard_B1ms` (ví dụ `koreacentral` hoặc `eastasia`).

---

## Bước 2: Clone code & Build Docker Image trên Azure Container Registry
Trong Azure Cloud Shell:

```bash
git clone https://github.com/TylerNguyenVN/Dien-toan-dam-may.git
cd Dien-toan-dam-may/infra/terraform/azure

export REGION="koreacentral"          # đổi thành vùng có Standard_B1ms ở Bước 1
export ALERT_EMAIL="taint2360@ut.edu.vn"

terraform init

# 2.1 Tạo Resource Group + Container Registry trước
terraform apply -target=azurerm_container_registry.acr \
  -var="location=$REGION" \
  -var="alert_email=$ALERT_EMAIL" \
  -auto-approve

# 2.2 Import Docker image đã build từ GitHub Actions (GHCR) vào ACR
# (Lưu ý: gói Azure for Students chặn ACR Tasks `az acr build`, nên dùng `az acr import`)
ACR_NAME=$(terraform output -raw acr_name)
az acr import \
  --name "$ACR_NAME" \
  --source ghcr.io/tylernguyenvn/dien-toan-dam-may:v1 \
  --image csv-analytics:v1 \
  --force
```

---

## Bước 3: Triển khai toàn bộ hạ tầng bằng Terraform

```bash
terraform apply \
  -var="location=$REGION" \
  -var="alert_email=$ALERT_EMAIL" \
  -auto-approve
```
*(Quá trình tạo PostgreSQL Private VNet + Container Apps mất khoảng 5–7 phút).*

Lấy URL ứng dụng HTTPS vừa triển khai:
```bash
API_URL=$(terraform output -raw api_https_url)
echo "Live Dashboard URL: $API_URL"
```
Mở `$API_URL` trên trình duyệt và `$API_URL/docs` để kiểm tra Swagger.

---

## Bước 4: Chạy kiểm thử nghiệm thu trực tiếp trên Cloud & Thu thập bằng chứng
Quay về thư mục gốc repo trong Cloud Shell:

```bash
cd ../../..
python3 -m pip install httpx
python3 scripts/generate_dataset.py --rows 100 --seed 42 --output-csv data/reference_dataset.csv --output-metrics data/reference_metrics.json
python3 scripts/generate_dataset.py --rows 100000 --seed 42 --output-csv data/benchmark_100k.csv --output-metrics data/benchmark_100k_metrics.json

python3 scripts/verify_cloud_deployment.py \
  --base-url "$API_URL" \
  --concurrency 10 \
  --duration-sec 20 \
  --output evidence_cloud.json
```
Script này tự động kiểm tra và lưu vào `evidence_cloud.json`:
- Gọi API trực tiếp không token (`401`), token sai (`401`), Analyst (`403`), Owner (`202`).
- **Test 1**: Upload `benchmark_100k.csv`, đối soát khớp 100% số nguyên với `benchmark_100k_metrics.json`.
- **Test 2**: Nạp 100k dòng trong lúc 10 luồng đọc đồng thời Dashboard → đo `median_ms`, `p95_ms`, `error_rate`.
- **Test 3**: Retry cùng job đã xong → idempotent no-op, không cộng trùng.
- **Failure Drill**: Crash tại dòng 30,000 → Dashboard giữ nguyên version cũ (`200 OK`) → bấm Retry để phục hồi sang version mới.

---

## Bước 5: Demo CI/CD & Rollback Revision (Bắt buộc theo đề bài)
```bash
RG_NAME=$(terraform -chdir=infra/terraform/azure output -raw resource_group_name)
API_APP=$(terraform -chdir=infra/terraform/azure output -raw api_container_app_name)
ACR_SERVER=$(terraform -chdir=infra/terraform/azure output -raw acr_login_server)

# Import revision v2 vào ACR (từ tag latest trên GHCR) và cập nhật revision mới
az acr import \
  --name "$ACR_NAME" \
  --source ghcr.io/tylernguyenvn/dien-toan-dam-may:latest \
  --image csv-analytics:v2 \
  --force
az containerapp update --name "$API_APP" --resource-group "$RG_NAME" \
  --image "${ACR_SERVER}/csv-analytics:v2" --revision-suffix v2

# Liệt kê revisions & Rollback 100% traffic về revision v1
az containerapp revision list --name "$API_APP" --resource-group "$RG_NAME" -o table
REV1=$(az containerapp revision list --name "$API_APP" --resource-group "$RG_NAME" --query "[0].name" -o tsv)
az containerapp ingress traffic set --name "$API_APP" --resource-group "$RG_NAME" --revision-weight "${REV1}=100"
```

---

## Bước 6: Kiểm tra Log, Monitoring & Alert
1. Trên Azure Portal vào **Log Analytics Workspace** (`law-csvlab09-xxxxxx`) → **Logs**, chạy KQL xem các sự kiện JSON:
   ```kusto
   ContainerAppConsoleLogs_CL
   | where Log_s has_any ("JOB_STARTED", "JOB_COMPLETED", "JOB_FAILED", "OUTBOX_PUBLISHED")
   | project TimeGenerated, ContainerAppName_s, Log_s
   | order by TimeGenerated desc
   ```
2. Vào **Monitor → Alerts** để chụp lại Alert `alert-csvlab09-job-failed` đã kích hoạt sau bài Failure Drill (và email nhận được).

---

## Bước 7: Dự toán chi phí & Dọn dẹp sau khi bảo vệ
- **PostgreSQL Flexible Server `B_Standard_B1ms` (32GB)**: ~$12–$15/tháng (tốn theo giờ bật; nếu chạy demo 1 tuần hết ~$3–$4 trừ vào $100 Azure for Students).
- **Container Apps (API + Worker), Container Registry Basic (~$5/tháng), Blob Storage (<1GB), Service Bus Basic (~$0.05/tháng), Key Vault**: Tổng dự kiến ~$18–$22/tháng (nếu chạy liên tục 24/7), hoàn toàn nằm trong quỹ $100 sinh viên.

Sau khi bảo vệ xong, **xóa toàn bộ tài nguyên ngay** để tránh đốt credit:
```bash
cd infra/terraform/azure
terraform destroy -var="location=$REGION" -var="alert_email=$ALERT_EMAIL" -auto-approve
```
Sau đó mở Azure Portal → **Resource groups** kiểm tra lại `rg-csvlab09-...` đã biến mất hoàn toàn.
