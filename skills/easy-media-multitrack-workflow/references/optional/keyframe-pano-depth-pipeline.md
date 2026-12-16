内容：多镜位一致房间的「深度＋360° 全景」关键帧双路线生图顺序与提示词要点（路线 1 白膜／路线 2 3d-ani 直生）；不默认的原因：属前端静态生图流程，仅在需要高一致场景首帧时启用

# 关键帧管线：深度 ＋ 360° 全景换景（双路线）

## 前置素材
- **360° 全景空房**：`krea2-t2i-kroma`（2:1），直接用原图、不切机位；色温与主光方向对齐底图（防换景后人物与房间冷暖割裂）。
- **角色全腿三视图卡（需换角时）**：`ideogram46-edit`（`magic_prompt: false`, `snapback: false`, 16:9），明写左 60% 排正／侧／背三张延伸至赤脚的完整全身、右 40% 塞满单张大脸肩特写（禁写否定词防多画背面）。

## 路线 1｜白膜起手（适合 MOSS 不熟的角色、或同底图套多角色）
1. **底图（`moss-t2i-realanatomy`，2MP 16:9，40 steps）**：依用户需求并读取 `moss/guide.md` 与 `moss-image-prompt-nsfw-v2.md` 写提示词；女角写成**匹配目标体态的平滑纯白无五官白膜**（先出图让用户确认再继续）。
2. **整身换角（`mmh3-img-edit-free`，4MP，默认 `swap_lora: true`）**：`<Picture 1>` 底图 + `<Picture 2>` 女角卡（+ `<Picture 3>` 男角卡）；读 `mmh3-img/edit-en.txt` 写段落，明写**彻底重建为真实肉体与五官（非仅给白膜上色）**。
3. **接共用的 Step 3 & 4**。

## 路线 2｜`3d-ani` 直生起手（适合 MOSS 认识的角色或有角色 LoRA）
1. **底图（`moss-t2i-3d-ani`，2MP 16:9，40 steps）**：依用户需求并读取 `moss/guide.md` 与 `moss-image-prompt-nsfw-v2.md` 直接生成目标角色（角色 LoRA：看参考图档名 `_lora-<name>` 或读 PNG metadata `prompt` 内的 `moss\char\`，有则挂对应 `0.6`；`asian`/`oval` 为可选，仅在用户要求时按 `moss-t2i-3d-ani` 卡片强度补挂；先出图让用户确认再继续）。
2. **（可选）整身换角（`mmh3-img-edit-free`，4MP，默认 `swap_lora: true`）**：若需进一步校准脸与体态一致性，输入 `<Picture 1>` 底图 + `<Picture 2>` 女角卡（+ `<Picture 3>` 男角卡），**换整个角色比只换脸更稳**；若底图角色已足够像可直接跳过此步。
3. **接共用的 Step 3 & 4**。

## 共用收尾｜背景深度 → 仅全景换景
3. **背景转深度图（`ideogram46-edit`，2MP，`magic_prompt: false`, `snapback: true`, `snapback_threshold: 25`）**
   - 输入：`image 1` 上一步成图。人物 100% 保留，仅将背景与支撑面转为平滑灰阶深度图（近亮远暗），清空旧材质与颜色。
4. **仅全景换背景（`ideogram46-edit`，2MP，`magic_prompt: false`, `snapback: true`, `snapback_threshold: 25`）**
   - 输入：`image 1` Step 3 深度图 + `image 2` 360° 全景原图。保持人物 100% 不动；仅将灰阶深度背景替换为 `image 2` 摊平后的直线透视房间（`rectilinear perspective, zero fisheye distortion`），贴合 `image 1` 透视平面并统一打光。
