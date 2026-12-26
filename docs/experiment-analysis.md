# OM2M 期末專題：正式實驗分析

來源：20261225_232719_28c8.zip（使用者於 WSL2 實際執行）。不含 warm-up；5、10、15 個邏輯設備 AE × Full、Periodic、Hybrid × 3 次，共 27 組，每組 180 秒、每設備每秒一筆、摘要窗 10 秒。種子 42–44，各次重複內不同策略使用相同種子，策略順序輪換。

## 驗證結果
- 27 組完成，5 PASS、22 WARN（嚴格完整性判定，不等同程式崩潰）。
- 原始資料寫入成功 48,600/48,600；收到 46,096 個通知（94.85%）。
- 中央成功寫入 20,009 筆，理論預期 20,880 筆；實際嘗試的寫入均成功，讀回筆數與成功寫入一致。
- 1,546/1,620 個模擬異常事件成功回報；Periodic/Hybrid 共 728 筆通知超過摘要窗截止點。
- 未觀察到原始／中央寫入錯誤、資源取樣錯誤或清理錯誤。

## 報告建議
以 5/10 台作為主要機制比較，以 15 台作為負載升高時的可靠性觀察。不是刪除 15 台結果，而是不把通知缺漏導致的資料下降歸功於收斂策略。
10 台三次平均：Full 1,800 次中央寫入、453,983.7 body bytes；Hybrid 340 次、103,520.7 bytes，分別少 81.11% 與 77.20%。Hybrid 180/180 模擬事件成功回報、p95 31.672 ms；Periodic 179/180、p95 8.017974 s。Full p95 32.236 ms。這不是 Hybrid 必然比 Full 快的證據。
10 台 IN-CSE JVM 平均 CPU 從 Full 8.638% 降到 Hybrid 2.465%（約 71.5% 相對下降），不能據此斷言整體系統 CPU 或網路頻寬下降。
15 台各策略皆有通知缺漏；Periodic 第一次實驗第 117–146 樣本序號連續 30 個序號沒有任何設備通知，原始 2,700 筆寫入皆成功。不能由此確認 OM2M、Docker、WSL2 或接收器哪一個是根因。

## 圖檔
- 01_central_load.png：中央成功寫入數、HTTP 請求 body bytes（KiB），每組三次平均。
- 02_event_latency.png：p95/p99，注意對數座標。
- 03_reliability.png：通知接收覆蓋率與事件回報覆蓋率（三次分子分母加總）。
- 04_cpu_cost.png：各元件 CPU，每次平均再取三次平均；誤差棒是三次平均的最小與最大值，不是信賴區間。
- 05_memory_cost.png：各元件記憶體，同樣以三次平均與範圍呈現；JVM/Python RSS 與 Docker memory usage 口徑不同，不宜直接加總。
- 06_notification_gap.png：15 台 Periodic 第一次的實際通知缺口。
- group_summary.csv：9 組條件的彙總數值。
- analyze.py：從原始 ZIP 重產上述圖表及 CSV 的腳本。

## 量測定義
中央寫入指成功建立 IN-CSE contentInstance。Payload 為 HTTP request body 大小，不含 HTTP header、TCP/IP 封包、回應或通知流量。事件延遲從安排的異常事件起點至首個符合事件的中央寫入成功確認；p95/p99 為三次實驗成功回報事件合併後採 nearest-rank 計算，未回報事件不納入延遲、另列覆蓋率。異常事件回報率是已知模擬事件的回報覆蓋率，不是以真實機床資料驗證異常偵測準確率。CPU 為單邏輯核心百分比；Python Simulator+Edge 同一程序，不能分辨兩者資源成本。Periodic/Hybrid 即使摘要筆數完整，也可能有超過時間窗或未送達的原始樣本。

## 重製
需要 Python 3、numpy、matplotlib。於解壓縮後的資料夾執行：
    python3 analyze.py /path/to/20261225_232719_28c8.zip --output analysis_output
腳本會以 ZIP 中的 all_trials.csv 和各組 detailed CSV 交叉檢查數量，並重產圖表與彙總。
