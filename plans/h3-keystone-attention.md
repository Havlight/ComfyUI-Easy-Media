# H3 Anchor 改用 Keystone Attention

日期：2026-11-29。實作基線：`main` `dc9a1ea`。依據：roycho87/geiru_context_suite `e959cf7`、roycho87/NerdNotes `03b1232`（測試 16–21）、NikoDemon80/ComfyUI-H3-Motion-Context 0.8.0 `949d3e5`。前一版做法見 [h3-geiru-anchor.md](h3-geiru-anchor.md)。狀態：程式與單元測試完成，實機驗證未跑。

## 為什麼改

作者在我們移植之後（`9279896`）換了接續的預設做法：

| 項目 | 前一版（method 2） | 作者現在的預設 |
| --- | --- | --- |
| 保護組合 | keystone + capstone + Late Lock | keystone + Keystone Attention |
| Context Noise | 0.8 | 1.0 |
| 鎖住的聲音 | 前 22 幀（37 個音訊步） | 整段重疊 39 幀（65 步） |

作者的量測（測試 19、20，海灘鏈）：30 段亮度約 −9%，keystone + capstone 是 −17%；代價是採樣慢 5–10%、頭髮動態少約 10%。拿掉 capstone 後，段尾不再被拉回錨點的結尾姿勢。

## 做法

22／17 的接續幾何、開頭片段、成片接縫歸屬、重新錨定都不變。

- **Keystone Attention**：`modules/motion_context/keystone_attention.py`，移植自作者的 `keystone_attention.py`，固定用套件預設：balance 20、13 個亮度區塊（31–33、36–44、47）、只從被帶過來的畫面讓出注意力。作者節點的自訂區塊、whole pie、接在尾端的潛空間都沒有搬。
  - 它替換這 13 個區塊的注意力 forward，只在噪聲遮罩同時有 keystone 與被鎖住的其他畫面時作用，其他呼叫照原本的 forward。
  - keystone 是遮罩為 0 的第一個潛空間；被帶過來的畫面是遮罩低於 0.5 的其他鎖定列。Context Noise 1.0 下是潛空間 4–6。
  - 模型不是 H3 時報錯，不靜默略過。
- **聲音**：鎖住整段重疊的聲音，重畫的 17 幀配合上一段的聲音生成。最後 12 個音訊步漸放（NikoDemon80 的 `sound_release`），不會早於鎖定畫面的結尾。前一段不是採樣結果時鎖滿 39 幀畫面，聲音在接縫直接切換，與之前相同。
- **二採**：鎖高解析度的 22 幀與 keystone，同樣開 Keystone Attention，不加 Context Noise。作者沒有二採，這是我們的選擇，實測後再確認。
- **移除**：capstone、Late Lock、`anchor_placement`、`anchor_late` 與 Anchor 節點的 `sigmas` 輸入。
- **設定**：`anchor_noise`（0、0.6、0.8、1，預設 1）、`anchor_attention`（預設開）、`anchor_restart`。計畫檔 `anchor` 的物件只接受 `noise`、`attention`、`restart`。重新錨定的段落沒有 keystone，`attention` 對它沒有作用。
- **舊結果**：`ANCHOR_METHOD` 改為 3，之前的 Anchor 結果顯示為需要重跑。不保留舊設定的相容。

## 沒做的

- 片長與音訊格對齊（作者測試 18：前一段長度減 39 不是 3 的倍數時，聲音逐段變大）。先量我們有沒有這個現象，再決定要不要做成規劃提示。
- Hybrid Windows、Window Director、Chain Upscale、Sparse Hold、接縫第一幀校正亮度。
- Anchor 支援 SelfLift。

## 測試

- `tests/test_h3_anchor.py`：設定與簽章、聲音鎖 65 步與漸放、keystone 取法、節點與專案流程。
- `tests/test_h3_keystone_attention.py`：keystone 與 context 列的判定、平衡後的注意力對照整張權重算出的結果（三條路徑）、安裝只改 13 個區塊且只在有 keystone 時作用、非 H3 模型報錯。
- 前端：`h3-anchor`、`h3-plan`、`TaskSegmentEditor`、`PreviewArea`、`h3-native-timing`。

## 實機驗證（需同意才排 GPU）

1. 同場景、同種子的 8–10 段 single 鏈，對照 `main` 的 Anchor：亮度、色偏、紋理、接縫、聲音有沒有逐段變大、接縫有沒有爆音。
2. 一條 4 段以上的 Dual 鏈，確認二採與開頭片段正常。
3. 看 log 的 `Keystone attention: balance x20 … the keystone gets a% -> b%`，確認在我們的 INT8 模型、Turbo LoRA、逐段 LoRA 下有作用。
4. 說話的段落：重畫的 17 幀嘴型是否跟得上鎖住的聲音。

## 2026-12-17 更新：跟上作者的新預設

依據 roycho87/geiru_context_suite `a4a74cc`（1.1.43）與 roycho87/NerdNotes 測試 24–27。上面寫的數值是 2026-11-29 當時的。

- **Keystone Attention 強度**：balance 20 改為 10（套件 1.1.27 起的預設）。作者 10 個場景各 20 段的量測，10 與 20 的亮度相當（−5.8% 對 −5.6%），5 略差，3 會滑掉。log 的字樣變成 `balance x10`。
- **Context Noise 預設**：1 改為 0.8（套件 1.1.28 起的預設，作者沒有附測試）。`ANCHOR_METHOD` 仍是 3：沿用預設值的舊 Anchor 結果因設定值不同而顯示為需要重跑，明確選了 0.8 以外數值的段落不受影響。
- **省顯存**：注意力最後一步的合成改成每 8192 個 token 一片，並直接寫進區塊的輸出，不再多一份整段大小的 float32 暫存。爆顯存時照原樣報錯並多一行說明，不攔下來重試（作者在 cudaMallocAsync 上重試會讓 ComfyUI 中止）。
- **沒有搬**：flash 核心路徑（只有 Linux）、節點自己的 `head_chunks` 設定、H3 Streamed Blocks 相容、套件新增的工作流節點。
