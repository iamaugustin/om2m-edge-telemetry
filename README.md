# 基於 oneM2M 分層服務架構之工業設備監測與事件導向資料收斂機制

**物聯網核心網路技術 — 期末專題**

本專題以 Eclipse OM2M 實作工業 CNC 設備監測情境，比較全量回報（Full）、週期性彙整（Periodic）與混合回報（Hybrid），探討在降低中央 CSE 資料處理負擔的同時，能否維持異常事件回報的即時性。

## 1. 系統架構

```mermaid
flowchart LR
    S["Device Simulator<br/>5 / 10 / 15 device AEs"] -->|Mca: Create CIN| MN["MN-CSE<br/>telemetry / SUB"]
    MN -->|Mca: Notification| E["Edge Processing AE<br/>Full / Periodic / Hybrid"]
    E -->|Mca: Create report CIN| IN["IN-CSE<br/>central reports"]
    MN <-->|Mcc: registration / routing| IN
```

- **Simulator**：模擬多台設備，每台設備具有獨立的 AE、Container 與 Subscription 資源；同一 Python 程序產生各設備的溫度及負載資料。
- **MN-CSE**：接收原始遙測資料，透過 Subscription / Notification 將 CIN 內容通知 Edge AE。
- **Edge Processing AE**：進行閾值判斷、時間窗彙整及異常資料回報，不修改 OM2M 核心、不使用 IPE。
- **IN-CSE**：保存中央回報資料。
- **Mcc**：MN-CSE 與 IN-CSE 的註冊及跨 CSE 存取。實驗回報由 Edge AE 直接透過 Mca 寫入 IN-CSE，並非以 Mcc 轉送所有遙測資料。

| 策略 | 週期性摘要 | 即時回報 |
|---|---|---|
| Full | 無 | 每筆原始資料 |
| Periodic | 每 10 秒彙整 | 無 |
| Hybrid | 每 10 秒彙整 | 每筆異常樣本 |

Periodic 與 Hybrid 的週期性摘要均包含時間窗內收到的正常與異常樣本。
Hybrid 針對每筆異常樣本額外進行即時回報，以兼顧資料收斂與事件即時性。

## 2. 專案結構

```text
.
├── docker-compose.yml
├── docker/
│   ├── Dockerfile
│   └── prepare-om2m.sh
├── om2m_smoke_test.py
├── om2m_reporting.py
├── benchmark.py
├── benchmark_results/
│   └── 20261225_232719_28c8/    # 正式實驗原始資料
├── deployment_verification/    # 雙容器功能驗證
├── analysis/
│   ├── analyze.py
│   └── group_summary.csv
├── figures/                    # 正式實驗圖表
├── docs/
│   ├── experiment-analysis.md
│   └── environment.txt
└── README.md
```

## 3. 相依環境與部署

- Linux 或 WSL2（已於 WSL2 驗證）。
- Docker Engine / Docker Compose v2（驗證版本：2.38.2-desktop.1）。
- Python 3（開發環境 3.12.3）；Smoke Test、Reporting、Benchmark 僅依賴 Python 標準函式庫。
- Eclipse OM2M IN-CSE 與 MN-CSE 已建置的 Linux x86_64 產物（沿用課堂 Lab8、已含課堂 Notification 修正）。
- Docker 映像使用 `eclipse-temurin:8-jre-alpine`。
- 分析程式額外需要 NumPy 與 Matplotlib。

### 3.1 準備 OM2M 建置產物

本儲存庫不包含 OM2M Java 二進位建置產物。請先依課堂 Lab8 完成 IN-CSE 與 MN-CSE 的建置，再指定兩個目錄（各目錄須包含 `start.sh`、`plugins/` 及 `configuration/config.ini`）。

使用本專題原始目錄配置：

```bash
bash docker/prepare-om2m.sh
```

或指定自己的建置產物：

```bash
IN_SRC=/path/to/in-cse MN_SRC=/path/to/mn-cse bash docker/prepare-om2m.sh
```

腳本複製建置產物至本機 `.om2m-build/`，調整 CSE 位址與 MN-CSE 的遠端註冊設定；不修改來源目錄。若需重新準備產物，建議先備份或移除舊的 `.om2m-build/` 複本，以免殘留舊檔。

### 3.2 建置及啟動

```bash
docker compose config -q
docker compose build
docker compose up -d in-cse
```

待 IN-CSE 完成初始化後，確認 HTTP 200：

```bash
curl -i -H 'X-M2M-Origin: admin:admin' -H 'X-M2M-RI: check-in' \
  -H 'Accept: application/json' http://127.0.0.1:8080/~/in-cse/in-name
```

再啟動 MN-CSE：

```bash
docker compose up -d mn-cse
docker compose ps
docker compose logs --tail=40 mn-cse
```

| Service | Host URL | Docker 網路位址 |
|---|---|---|
| IN-CSE | http://127.0.0.1:8080/~/in-cse/in-name | in-cse:8080 |
| MN-CSE | http://127.0.0.1:8282/~/mn-cse/mn-name | mn-cse:8282 |

透過 IN-CSE 查詢註冊資訊及跨 CSE 路由：

```bash
curl -i -H 'X-M2M-Origin: admin:admin' -H 'X-M2M-RI: check-registration' \
  -H 'Accept: application/json' 'http://127.0.0.1:8080/~/in-cse/in-name?fu=1&ty=16'

curl -i -H 'X-M2M-Origin: admin:admin' -H 'X-M2M-RI: mcc-check' \
  -H 'Accept: application/json' http://127.0.0.1:8080/~/mn-cse/mn-name
```

### 3.3 Smoke Test

在 WSL2 中執行：

```bash
export NU_HOST="$(hostname -I | awk '{print $1}')"

python3 om2m_smoke_test.py --nu-host "$NU_HOST"
```

`NU_HOST` 必須是 MN-CSE 容器可存取的 Host IP。若上述自動取得的 IP 不正確，請手動設定為實際可達位址；不可使用容器內部的 127.0.0.1。

預期結果：

```text
[PASS] Simulator -> MN-CSE -> Notification -> Edge -> IN-CSE -> Readback
```

### 3.4 多設備功能展示

```bash
python3 -u om2m_reporting.py \
  --nu-host "$NU_HOST" --port 9200 \
  --devices 5 --duration 20 --window 10 --strategy all \
  --output deployment_verification
```

輸出包含每種策略的 CSV、JSON 及比較結果。若通知有缺漏或數據超過時間窗，程式會標示 WARN；請保留結果並檢查相關資料。

雙 CSE 容器化後實際驗證（5 台、20 秒，2026-12-26）：

| 指標 | Full | Periodic | Hybrid |
|---|---:|---:|---:|
| IN-CSE 回報數量 | 100 | 10 | 30 |
| HTTP request body bytes | 25,111 | 3,478 | 8,526 |
| 異常事件回報 | 10/10 | 10/10 | 10/10 |
| 異常事件回報 P95（秒） | 0.051997 | 8.031906 | 0.048797 |

此表是部署後功能驗證，不屬於下節正式效能實驗的 27 組數據。

## 4. 正式效能實驗

正式實驗使用 **WSL2 上的原生 IN-CSE JVM、Docker 化 MN-CSE，以及 Host Python Simulator + Edge AE**。完成實驗後才將兩個 CSE 改為 Docker Compose 部署，因此兩種環境的效能數據不可直接合併。

| 控制項 | 設定 |
|---|---|
| 設備數量 | 5、10、15 |
| 每台設備取樣間隔 | 1 秒 |
| 每次實驗時間 | 180 秒 |
| 彙整時間窗 | 10 秒 |
| 策略 | Full / Periodic / Hybrid |
| 重複次數 | 每組 3 次 |
| 模擬種子 | 42、43、44；同次重複跨策略使用相同種子 |
| 暖機與順序 | 一次暖機（不納入正式分析）、每次重複輪換策略順序 |
| 正式組數 | 27 |

### 4.1 重現正式實驗（非 Demo 必要步驟）

需另外啟動原生 IN-CSE 與單獨 Docker 化的 MN-CSE（依課堂 Lab8 設定），並確保 8080 / 8282 未被 Compose 占用。既有 Compose 容器若仍啟動，可使用 `docker compose stop` 先停止，避免連接埠衝突。

在原正式環境執行：

```bash
python3 -u benchmark.py \
  --nu-host "$NU_HOST" \
  --devices 5 10 15 --duration 180 --repeats 3 \
  --window 10 --interval 1 --spread 0.8 --seed 42 \
  --port 9200 --docker-container om2m_mncse \
  --sample-interval 1 --docker-interval 5 --pause 3 --cleanup
```

原生 IN-CSE PID 預設透過 TCP 8080 的 listener 偵測，必要時加上 `--in-pid <JVM_PID>`。MN-CSE 容器名稱若不同，請修改 `--docker-container`。

**注意：** `benchmark.py` 使用 Linux process CPU/RSS 量測原生 IN-CSE，不適用於雙 CSE Compose 環境的 IN-CSE 資源量測。正式資料已保存，不需為了 Demo 重新執行 27 組。

### 4.2 主要結果

10 台設備、三次實驗的彙整結果：

| 指標 | Full | Periodic | Hybrid |
|---|---:|---:|---:|
| 中央平均回報筆數 | 1,800 | 180 | 340 |
| 平均 HTTP request body bytes | 453,983.7 | 62,948.0 | 103,520.7 |
| 異常事件回報 | 180/180 | 179/180 | 180/180 |
| 異常事件 P95（秒） | 0.032236 | 8.017974 | 0.031672 |
| IN-CSE 平均 CPU（%） | 8.64 | 2.15 | 2.47 |

相較於 Full，Hybrid 在此條件下的中央寫入數量減少 81.1%，HTTP request body 大小減少 77.2%，維持接近 Full 的事件回報延遲。

![Central reporting burden](figures/01_central_load.png)

![Abnormal-event reporting latency](figures/02_event_latency.png)

全部 27 組完成，48,600 筆原始資料皆成功寫入；5 組 PASS、22 組 WARN。15 台設備時三種策略皆出現通知缺漏，因此較低的中央回報數也可能由通知缺漏造成，不能全歸因於資料收斂。此現象說明在本環境中，中央資料減量不等同於整體服務擴展性已改善；通知缺漏的根因尚未確定。

![Reliability](figures/03_reliability.png)

### 4.3 重產分析

在虛擬環境安裝分析套件：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install numpy matplotlib

python3 -m zipfile -c /tmp/om2m-formal.zip \
  benchmark_results/20261225_232719_28c8

python3 analysis/analyze.py /tmp/om2m-formal.zip --output analysis/reproduced
```

量測口徑：

- 中央回報數量：成功建立的 IN-CSE CIN 數。
- Payload：HTTP request body bytes，不是包含通訊標頭、回應及通知的總網路流量。
- 事件延遲：安排的異常事件起點至首個相符的中央寫入成功確認；p95/p99 為成功回報事件合併後的 nearest-rank 百分位數，未回報事件另列覆蓋率。
- CPU：以一個邏輯核心為 100%；Python Simulator 與 Edge AE 為同一程序，不單獨量測 Edge 成本。
- 事件回報率：模擬事件的回報覆蓋率，不代表真實工業異常診斷準確率。

完整分析見 [experiment-analysis.md](docs/experiment-analysis.md)，主機環境與建置版本見 [environment.txt](docs/environment.txt)。

## 5. 停止部署

```bash
docker compose stop
```

若需要移除 Compose 容器與專案網路：

```bash
docker compose down
```

本專題沒有額外配置持久化 volume；移除容器會失去其容器內部 OM2M 資源與狀態。正式實驗的 CSV、JSON 與圖表保存於 Host，不受影響。

## 6. 結論及限制

Hybrid 可在本實驗的 5 至 10 台設備條件下，達成中央資料收斂與低延遲異常回報；但原始資料仍逐筆寫入 MN-CSE，因此沒有直接降低感測端的回報頻率或 MN-CSE 的原始寫入量。15 台設備時出現通知可靠性問題，後續可評估可靠佇列、缺漏偵測與補取、通知重試及多 MN-CSE 分層分流。

本專題為課程研究原型，未宣稱具備生產環境安全性、完整 oneM2M 一致性或實體設備驗證。本地管理用測試身分不應用於公開服務或生產部署。

### OM2M Version and Host Configuration

- Eclipse OM2M 1.5.0 (commit b300d34e)
- Intel Core i7-1065G7, 8 logical CPUs
- WSL2 memory: 7.6 GiB
- OpenJDK 1.8.0_514
- Python 3.12.3
- Docker Compose 2.38.2-desktop.1

Local OM2M source changes are recorded in
docs/om2m-local-changes.patch.
